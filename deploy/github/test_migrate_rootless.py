import subprocess
from pathlib import Path

import pytest


SCRIPT = Path(__file__).with_name("migrate-rootless.sh")


def helper(command, *args):
    return subprocess.run(
        ["bash", "-c", f'source "$1"; shift; {command} "$@"', "bash",
         str(SCRIPT), *map(str, args)],
        capture_output=True,
        text=True,
    )


def test_valid_tree(tmp_path):
    (tmp_path / "sub").mkdir()
    (tmp_path / "sub" / "note.md").write_text("note")
    assert helper("validate_tree", tmp_path).returncode == 0


@pytest.mark.parametrize("kind", ["symlink", "fifo"])
def test_unsafe_tree(tmp_path, kind):
    import os

    if kind == "symlink":
        (tmp_path / "entry").symlink_to("/etc/passwd")
    else:
        os.mkfifo(tmp_path / "entry")
    assert helper("validate_tree", tmp_path).returncode != 0


def test_reject_symlink_tree_root(tmp_path):
    target = tmp_path / "target"
    target.mkdir()
    link = tmp_path / "link"
    link.symlink_to(target)
    assert helper("validate_tree", link).returncode != 0


def test_reject_symlink_secret(tmp_path):
    target = tmp_path / "secret"
    target.touch()
    link = tmp_path / "link"
    link.symlink_to(target)
    assert helper("validate_file", target).returncode == 0
    assert helper("validate_file", link).returncode != 0


@pytest.mark.parametrize("contents,expected", [
    ("zateya-runner:100000:65536\n", "100999"),
    ("zateya-runner:100000:999\n", None),
    ("zateya-runner:100000:65536\nzateya-runner:200000:65536\n", None),
    ("another-user:100000:65536\n", None),
])
def test_subordinate_mapping(tmp_path, contents, expected):
    subids = tmp_path / "subids"
    subids.write_text(contents)
    result = helper("mapped_id", subids)
    if expected is None:
        assert result.returncode != 0
    else:
        assert result.returncode == 0
        assert result.stdout.strip() == expected


@pytest.mark.parametrize("mapping,expected", [
    ("0 996 1\n1 100000 65536\n", "100999"),
    ("0 996 1\n1 100000 10\n", None),
])
def test_actual_container_mapping(mapping, expected):
    result = subprocess.run(
        ["bash", "-c", 'source "$1"; mapped_container_id', "bash", str(SCRIPT)],
        input=mapping, capture_output=True, text=True,
    )
    if expected is None:
        assert result.returncode != 0
    else:
        assert result.returncode == 0
        assert result.stdout.strip() == expected
