import os
import subprocess
from pathlib import Path

import pytest


SCRIPT = Path(__file__).with_name("prepare-data.sh")


def project(tmp_path, user=None):
    user = user or f"{os.getuid()}:{os.getgid()}"
    root = tmp_path / "project"
    (root / "deploy").mkdir(parents=True)
    script = root / "deploy/prepare-data.sh"
    script.write_bytes(SCRIPT.read_bytes())
    script.chmod(0o755)
    (root / "docker-compose.yml").write_text("services: {}\n")
    bin_dir = root / "mock-bin"
    bin_dir.mkdir()
    docker = bin_dir / "docker"
    docker.write_text(
        "#!/usr/bin/env python3\n"
        "import json\n"
        f"print(json.dumps({{'services': {{'backend': {{'user': {user!r}}}}}}}))\n"
    )
    docker.chmod(0o755)
    env = {"PATH": str(bin_dir) + os.pathsep + os.environ["PATH"],
           "HOME": os.environ.get("HOME", str(tmp_path))}
    return root, env


def test_prepare_data_is_repeatable_and_preserves_existing_data(tmp_path):
    root, env = project(tmp_path)
    marker = root / "data/archive/session/kept.bin"
    marker.parent.mkdir(parents=True)
    marker.write_bytes(b"keep")
    note = root / "data/obsidian/folder/note.md"
    note.parent.mkdir(parents=True)
    note.write_text("test note")
    key = root / "data/ssh/id_ed25519"
    key.parent.mkdir(parents=True)
    key.write_bytes(b"private")
    key.chmod(0o644)
    known = root / "data/ssh/known_hosts"
    known.write_text("github.example ssh-ed25519 test\n")
    known.chmod(0o600)
    signing = root / "data/firmware-signing/ota-p256.pem"
    signing.parent.mkdir(parents=True)
    signing.parent.chmod(0o2700)
    signing.write_bytes(b"test key")
    signing.chmod(0o644)

    unchanged = [marker, marker.parent, note, note.parent, known]
    original_ctime = {path: path.stat().st_ctime_ns for path in unchanged}

    result = subprocess.run([str(root / "deploy/prepare-data.sh")], env=env,
                            text=True, capture_output=True)
    assert result.returncode == 0, result.stderr
    assert {path: path.stat().st_ctime_ns for path in unchanged} == original_ctime
    assert marker.read_bytes() == b"keep"
    assert key.stat().st_mode & 0o777 == 0o600
    assert known.stat().st_mode & 0o777 == 0o600
    assert (root / "data/ssh").stat().st_mode & 0o777 == 0o700
    assert signing.stat().st_mode & 0o7777 == 0o600
    assert signing.parent.stat().st_mode & 0o7777 == 0o700

    prepared = {path: path.stat().st_ctime_ns for path in (root / "data").rglob("*")}
    result = subprocess.run([str(root / "deploy/prepare-data.sh")], env=env,
                            text=True, capture_output=True)
    assert result.returncode == 0, result.stderr
    assert {path: path.stat().st_ctime_ns for path in prepared} == prepared


def test_prepare_data_refuses_root_container_user(tmp_path):
    root, env = project(tmp_path, "0:0")
    result = subprocess.run([str(root / "deploy/prepare-data.sh")], env=env,
                            text=True, capture_output=True)
    assert result.returncode != 0
    assert "non-root UID:GID" in result.stderr


def test_prepare_data_refuses_symlink_in_data_tree(tmp_path):
    root, env = project(tmp_path)
    (root / "data/archive").mkdir(parents=True)
    outside = tmp_path / "outside"
    outside.mkdir()
    (root / "data/archive/external").symlink_to(outside, target_is_directory=True)
    result = subprocess.run([str(root / "deploy/prepare-data.sh")], env=env,
                            text=True, capture_output=True)
    assert result.returncode != 0
    assert "Refusing symlink" in result.stderr
    assert outside.stat().st_uid == os.getuid()


def test_symlink_in_last_tree_prevents_all_permission_changes(tmp_path):
    root, env = project(tmp_path)
    key = root / "data/ssh/id_ed25519"
    key.parent.mkdir(parents=True)
    key.write_bytes(b"test")
    key.chmod(0o644)
    original_ctime = key.stat().st_ctime_ns
    signing = root / "data/firmware-signing"
    signing.mkdir()
    (signing / "dangling").symlink_to(tmp_path / "missing")

    result = subprocess.run([str(root / "deploy/prepare-data.sh")], env=env,
                            text=True, capture_output=True)
    assert result.returncode != 0
    assert "Refusing symlink" in result.stderr
    assert key.stat().st_mode & 0o777 == 0o644
    assert key.stat().st_ctime_ns == original_ctime
    assert not (root / "data/archive").exists()


def test_preflight_find_failure_is_not_ignored(tmp_path):
    root, env = project(tmp_path)
    archive = root / "data/archive"
    archive.mkdir(parents=True)
    find = root / "mock-bin/find"
    find.write_text("#!/bin/sh\necho 'test find failed' >&2\nexit 1\n")
    find.chmod(0o755)
    original_ctime = archive.stat().st_ctime_ns

    result = subprocess.run([str(root / "deploy/prepare-data.sh")], env=env,
                            text=True, capture_output=True)
    assert result.returncode != 0
    assert "test find failed" in result.stderr
    assert archive.stat().st_ctime_ns == original_ctime
    assert not (root / "data/ssh").exists()


@pytest.mark.skipif(os.geteuid() == 0, reason="root can change file ownership")
def test_nonroot_cannot_silently_leave_wrong_owner(tmp_path):
    root, env = project(tmp_path, f"{os.getuid() + 1}:{os.getgid()}")
    marker = root / "data/archive/marker"
    marker.parent.mkdir(parents=True)
    marker.write_bytes(b"test")

    result = subprocess.run([str(root / "deploy/prepare-data.sh")], env=env,
                            text=True, capture_output=True)
    assert result.returncode != 0
    assert marker.stat().st_uid == os.getuid()
