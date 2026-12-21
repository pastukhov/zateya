import base64
import hashlib
import json

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from fastapi.testclient import TestClient

from backend.src.voice_gateway.app import create_app
from backend.src.voice_gateway.config import SecurityConfig


DEVICE = "001122334455"
TOKEN = "device-token"
HEADERS = {"X-Device-Id": DEVICE, "Authorization": f"Bearer {TOKEN}"}


def release_tree(root, seq=2, board="sticks3", *, key=None, signed_board=None,
                 layout="ota-v1", manifest_overrides=None):
    if key is None:
        key = ec.generate_private_key(ec.SECP256R1())
    image = b"small signed firmware fixture " + board.encode()
    digest = hashlib.sha256(image).hexdigest()
    public = key.public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
    )
    public_der = key.public_key().public_bytes(
        serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo
    )
    manifest = {
        "schema": 1, "board": signed_board or board, "layout": layout, "release_seq": seq,
        "git_revision": "a" * 40, "size": len(image), "sha256": digest,
        "image_path": f"/api/firmware/images/{digest}.bin",
        "key_id": hashlib.sha256(public_der).hexdigest()[:16],
    }
    manifest.update(manifest_overrides or {})
    raw = json.dumps(manifest, sort_keys=True, separators=(",", ":")).encode()
    signature = key.sign(raw, ec.ECDSA(hashes.SHA256()))
    envelope = {
        "manifest_b64": base64.b64encode(raw).decode(),
        "signature_b64": base64.b64encode(signature).decode(),
    }
    board_root = root if board == "sticks3" else root / "boards" / board
    candidate = board_root / "releases" / str(seq)
    candidate.mkdir(parents=True)
    (candidate / "image.bin").write_bytes(image)
    (candidate / "envelope.json").write_text(json.dumps(envelope))
    (root / "trusted_public.pem").write_bytes(public)
    (board_root / "stable.json").write_text(json.dumps({"release_seq": seq, "sha256": digest}))
    return image, digest, candidate


def app_for(tmp_path, monkeypatch):
    monkeypatch.setenv("VOICE_DEVICE_TOKENS", json.dumps({DEVICE: TOKEN}))
    root = tmp_path / "firmware"
    monkeypatch.setenv("FIRMWARE_RELEASE_ROOT", str(root))
    app = create_app(archive_root=tmp_path / "archive",
                     security=SecurityConfig(api_key="unrelated-global-token", auth_enabled=True))
    return TestClient(app), root


def test_firmware_is_private_and_only_explicit_stable_is_served(tmp_path, monkeypatch):
    client, root = app_for(tmp_path, monkeypatch)
    image, digest, _ = release_tree(root)
    with client:
        path = "/api/firmware/manifest?board=sticks3&layout=ota-v1&current_seq=0"
        assert client.get(path).status_code == 401
        assert client.get(path, headers={"Authorization": "Bearer wrong", "X-Device-Id": DEVICE}).status_code == 401
        response = client.get(path, headers=HEADERS)
        assert response.status_code == 200
        assert "signature_b64" in response.json()
        assert client.get(path.replace("current_seq=0", "current_seq=2"), headers=HEADERS).status_code == 204
        assert client.get(path.replace("board=sticks3", "board=other"), headers=HEADERS).status_code == 204
        assert client.get(f"/api/firmware/images/{digest}.bin").status_code == 401
        image_response = client.get(f"/api/firmware/images/{digest}.bin", headers=HEADERS)
        assert image_response.status_code == 200
        assert image_response.content == image
        assert image_response.headers["etag"] == digest
        assert image_response.headers["content-length"] == str(len(image))
        assert client.get(f"/api/firmware/images/{'0' * 64}.bin", headers=HEADERS).status_code == 404


def test_corrupt_or_unpublished_release_never_reaches_device(tmp_path, monkeypatch):
    client, root = app_for(tmp_path, monkeypatch)
    image, digest, candidate = release_tree(root)
    with client:
        path = "/api/firmware/manifest?board=sticks3&layout=ota-v1&current_seq=0"
        (root / "stable.json").unlink()
        assert client.get(path, headers=HEADERS).status_code == 204
        (root / "stable.json").write_text(json.dumps({"release_seq": 2, "sha256": digest}))
        (candidate / "image.bin").write_bytes(image + b"tampered")
        assert client.get(path, headers=HEADERS).status_code == 204
        assert client.get(f"/api/firmware/images/{digest}.bin", headers=HEADERS).status_code == 404
        (candidate / "image.bin").write_bytes(image)
        (root / "trusted_public.pem").write_text("wrong key")
        assert client.get(path, headers=HEADERS).status_code == 204


def manifest_path(board, seq=0, layout="ota-v1"):
    return f"/api/firmware/manifest?board={board}&layout={layout}&current_seq={seq}"


def test_independent_board_releases_use_common_key(tmp_path, monkeypatch):
    client, root = app_for(tmp_path, monkeypatch)
    key = ec.generate_private_key(ec.SECP256R1())
    releases = {
        board: release_tree(root, seq, board, key=key)
        for seq, board in enumerate(("sticks3", "cores3-lite", "capsule"), 2)
    }
    with client:
        for seq, (board, (image, digest, candidate)) in enumerate(releases.items(), 2):
            if board != "sticks3":
                assert not (candidate.parent.parent / "trusted_public.pem").exists()
            response = client.get(manifest_path(board), headers=HEADERS)
            assert response.status_code == 200
            manifest = json.loads(base64.b64decode(response.json()["manifest_b64"]))
            assert manifest["board"] == board
            assert manifest["sha256"] == digest
            assert manifest["release_seq"] == seq
            assert client.get(manifest_path(board, seq), headers=HEADERS).status_code == 204
            assert client.get(manifest_path(board, layout="factory"), headers=HEADERS).status_code == 204
            assert client.get(manifest_path(board)).status_code == 401
            path = manifest["image_path"]
            assert client.get(path).status_code == 401
            assert client.get(path, headers=HEADERS).content == image


def test_wrong_board_or_layout_never_served(tmp_path, monkeypatch):
    client, root = app_for(tmp_path, monkeypatch)
    key = ec.generate_private_key(ec.SECP256R1())
    _, digest, _ = release_tree(root, board="capsule", signed_board="sticks3", key=key)
    _, other_digest, _ = release_tree(root, board="cores3-lite", layout="factory", key=key)
    with client:
        assert client.get(manifest_path("capsule"), headers=HEADERS).status_code == 204
        assert client.get(manifest_path("sticks3"), headers=HEADERS).status_code == 204
        assert client.get(manifest_path("cores3-lite"), headers=HEADERS).status_code == 204
        for rejected_digest in (digest, other_digest):
            assert client.get(f"/api/firmware/images/{rejected_digest}.bin", headers=HEADERS).status_code == 404


def test_board_directory_key_cannot_override_trust(tmp_path, monkeypatch):
    client, root = app_for(tmp_path, monkeypatch)
    _, digest, _ = release_tree(root, board="capsule")
    (root / "trusted_public.pem").rename(root / "boards/capsule/trusted_public.pem")
    wrong_key = ec.generate_private_key(ec.SECP256R1()).public_key()
    (root / "trusted_public.pem").write_bytes(wrong_key.public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
    ))
    with client:
        assert client.get(manifest_path("capsule"), headers=HEADERS).status_code == 204
        assert client.get(f"/api/firmware/images/{digest}.bin", headers=HEADERS).status_code == 404


def test_signed_out_of_range_sequence_refused(tmp_path, monkeypatch):
    client, root = app_for(tmp_path, monkeypatch)
    _, digest, _ = release_tree(root, seq=0x100000000, board="capsule")
    with client:
        assert client.get(manifest_path("capsule"), headers=HEADERS).status_code == 204
        assert client.get(f"/api/firmware/images/{digest}.bin", headers=HEADERS).status_code == 404


def test_signed_invalid_metadata_type_refused(tmp_path, monkeypatch):
    client, root = app_for(tmp_path, monkeypatch)
    _, digest, _ = release_tree(root, board="capsule", manifest_overrides={"schema": True})
    with client:
        assert client.get(manifest_path("capsule"), headers=HEADERS).status_code == 204
        assert client.get(f"/api/firmware/images/{digest}.bin", headers=HEADERS).status_code == 404
