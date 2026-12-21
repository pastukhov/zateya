import importlib.util
import json
from pathlib import Path

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec


SOURCE = Path(__file__).with_name("build-release.py")
SPEC = importlib.util.spec_from_file_location("zateya_build_release", SOURCE)
release = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(release)


def signing_key():
    return ec.generate_private_key(ec.SECP256R1())


def test_signed_envelope_rejects_modified_image_manifest_and_key():
    key = signing_key()
    image = b"firmware image bytes"
    envelope = release.make_envelope(image, 5, "a" * 40, key)
    manifest = release.verify_envelope(envelope, image, key.public_key())
    assert manifest["release_seq"] == 5
    assert manifest["size"] == len(image)
    with pytest.raises(ValueError):
        release.verify_envelope(envelope, image + b"changed", key.public_key())
    with pytest.raises(ValueError):
        release.verify_envelope(envelope, image, signing_key().public_key())
    tampered = dict(envelope)
    tampered["manifest_b64"] = envelope["manifest_b64"][:-4] + "AAAA"
    with pytest.raises(ValueError):
        release.verify_envelope(tampered, image, key.public_key())
    with pytest.raises(ValueError):
        release.make_envelope(image, 6, "not-a-git-revision", key)
    with pytest.raises(ValueError):
        release.make_envelope(b"", 6, "a" * 40, key)
    with pytest.raises(ValueError):
        release.make_envelope(image, 0x100000000, "a" * 40, key)


def test_publish_is_explicit_atomic_and_cannot_change_existing_sequence(tmp_path):
    key = signing_key()
    signing = tmp_path / "signing"
    signing.mkdir()
    public = key.public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
    )
    (signing / "ota-p256-public.pem").write_bytes(public)
    root = tmp_path / "firmware"
    candidate = root / "releases" / "5"
    candidate.mkdir(parents=True)
    image = b"firmware image bytes"
    (candidate / "image.bin").write_bytes(image)
    (candidate / "envelope.json").write_text(json.dumps(
        release.make_envelope(image, 5, "a" * 40, key)
    ))
    (root / "trusted_public.pem").write_bytes(public)
    assert not (root / "stable.json").exists()
    first = release.publish(root, signing, 5)
    assert first["release_seq"] == 5
    assert release.publish(root, signing, 5) == first
    (candidate / "image.bin").write_bytes(b"changed")
    with pytest.raises(ValueError):
        release.publish(root, signing, 5)
    assert json.loads((root / "stable.json").read_text()) == first


def test_publish_refuses_different_trusted_key(tmp_path):
    key = signing_key()
    signing = tmp_path / "signing"
    signing.mkdir()
    signing_public = key.public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
    )
    (signing / "ota-p256-public.pem").write_bytes(signing_public)
    root = tmp_path / "firmware"
    candidate = root / "releases" / "1"
    candidate.mkdir(parents=True)
    image = b"test image"
    (candidate / "image.bin").write_bytes(image)
    (candidate / "envelope.json").write_text(json.dumps(
        release.make_envelope(image, 1, "b" * 40, key)
    ))
    other = signing_key().public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
    )
    (root / "trusted_public.pem").write_bytes(other)
    with pytest.raises(ValueError, match="trusted release key"):
        release.publish(root, signing, 1)
    assert not (root / "stable.json").exists()


def test_generated_trust_header_contains_only_public_key(tmp_path):
    key = signing_key()
    public = key.public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
    )
    private = key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )
    (tmp_path / "include").mkdir()
    release.write_trust_header(tmp_path, public, 11)
    header = (tmp_path / "include" / "voice_ota_release.h").read_bytes()
    assert b"VOICE_OTA_RELEASE_SEQ 11u" in header
    assert b"BEGIN PUBLIC KEY" in header
    assert private not in header
    assert b"BEGIN PRIVATE KEY" not in header


def test_builder_rejects_mismatched_key_pair_before_compiling(tmp_path):
    private_key = signing_key()
    other_public = signing_key().public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
    )
    signing = tmp_path / "signing"
    signing.mkdir()
    (signing / "ota-p256.pem").write_bytes(private_key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ))
    (signing / "ota-p256-public.pem").write_bytes(other_public)
    with pytest.raises(ValueError, match="key pair"):
        release.build_candidate(tmp_path / "unbuilt-firmware", tmp_path / "releases",
                                signing, 1, "a" * 40)
    assert not (tmp_path / "releases").exists()


def test_three_board_builds_and_publish_are_isolated(tmp_path, monkeypatch):
    key = signing_key()
    public = key.public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
    )
    signing = tmp_path / "signing"
    signing.mkdir()
    (signing / "ota-p256.pem").write_bytes(key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption(),
    ))
    (signing / "ota-p256-public.pem").write_bytes(public)
    firmware = tmp_path / "firmware"
    (firmware / "include").mkdir(parents=True)
    (firmware / "partitions.ota.csv").write_text("ota table")
    (firmware / "partitions.csv").write_text("factory table")
    root = tmp_path / "releases"

    def fake_build(args, *, cwd, check):
        assert cwd == firmware and check
        assert args[:3] == ["pio", "run", "-e"]
        board = args[3]
        defaults_name = "sdkconfig.defaults" if board == "sticks3" else f"sdkconfig.defaults.{board}"
        assert "CONFIG_BOOTLOADER_APP_ROLLBACK_ENABLE=y" in (firmware / defaults_name).read_text()
        assert not (firmware / f"sdkconfig.{board}").exists()
        partition_name = "partitions.ota.csv" if board == "cores3-lite" else "partitions.csv"
        assert (firmware / partition_name).read_text() == "ota table"
        (firmware / f"sdkconfig.{board}").write_text(
            f'CONFIG_PARTITION_TABLE_CUSTOM_FILENAME="{partition_name}"\n'
            'CONFIG_BOOTLOADER_APP_ROLLBACK_ENABLE=y\n'
        )
        output = firmware / ".pio" / "build" / board
        output.mkdir(parents=True)
        for name in ("firmware.bin", "bootloader.bin", "partitions.bin", "ota_data_initial.bin"):
            (output / name).write_bytes((board + name).encode())

    monkeypatch.setattr(release.subprocess, "run", fake_build)
    for board in release.BOARDS:
        defaults_name = "sdkconfig.defaults" if board == "sticks3" else f"sdkconfig.defaults.{board}"
        (firmware / defaults_name).write_text("# defaults\n")
        (firmware / f"sdkconfig.{board}").write_text("stale config")
        candidate = release.build_candidate(firmware, root, signing, 7, "a" * 40, board)
        board_dir = root if board == "sticks3" else root / "boards" / board
        assert candidate == board_dir / "releases" / "7"
        assert not (board_dir / "stable.json").exists()
        envelope = json.loads((candidate / "envelope.json").read_text())
        image = (candidate / "image.bin").read_bytes()
        manifest = release.verify_envelope(envelope, image, key.public_key(), board)
        assert manifest["board"] == board
        assert manifest["image_path"] == f"/api/firmware/images/{manifest['sha256']}.bin"
        for other in set(release.BOARDS) - {board}:
            with pytest.raises(ValueError):
                release.verify_envelope(envelope, image, key.public_key(), other)
        pointer = release.publish(root, signing, 7, board)
        assert json.loads((board_dir / "stable.json").read_text()) == pointer
    assert (root / "trusted_public.pem").read_bytes() == public
    assert not list((root / "boards").rglob("trusted_public.pem"))
    # Even correctly signed bytes may not be published under another board.
    capsule = root / "boards" / "capsule" / "releases" / "7"
    legacy = root / "releases" / "7"
    (capsule / "image.bin").write_bytes((legacy / "image.bin").read_bytes())
    (capsule / "envelope.json").write_bytes((legacy / "envelope.json").read_bytes())
    with pytest.raises(ValueError):
        release.publish(root, signing, 7, "capsule")
