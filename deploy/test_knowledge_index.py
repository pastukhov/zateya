import json
import os
import subprocess
from pathlib import Path

import pytest
import yaml


COMPOSE = Path(__file__).with_name("knowledge") / "compose.yml"


@pytest.fixture
def index_env(tmp_path):
    vault = tmp_path / "Синтетическое хранилище"
    vault.mkdir()
    return {
        "PATH": os.environ["PATH"],
        "HOME": str(tmp_path),
        "ZATEYA_INDEX_VAULT": str(vault),
        "ZATEYA_INDEX_NAME": vault.name,
        "LLM_API_KEY": "synthetic-key",
    }


def compose_config(env):
    return subprocess.run(
        [
            "docker", "compose", "--env-file", "/dev/null", "-p", "test-index",
            "-f", str(COMPOSE), "config", "--format", "json",
        ],
        env=env,
        text=True,
        capture_output=True,
        timeout=30,
    )


def test_index_compose_is_an_isolated_one_off_service(index_env):
    result = compose_config(index_env)
    assert result.returncode == 0, result.stderr
    config = json.loads(result.stdout)
    assert set(config["services"]) == {"index"}
    service = config["services"]["index"]
    assert service["image"] == "zateya-voice-gateway:latest"
    assert service["pull_policy"] == "never"
    assert service["network_mode"] == "none"
    assert service["read_only"] is True
    assert service["cap_drop"] == ["ALL"]
    assert service["security_opt"] == ["no-new-privileges:true"]
    assert service["restart"] == "no"
    assert service["tmpfs"] == ["/tmp:rw,noexec,nosuid,nodev,size=64m,mode=1777"]
    for key in (
        "build", "environment", "env_file", "user", "ports", "networks",
        "privileged", "devices", "cap_add", "depends_on", "volumes_from",
    ):
        assert not service.get(key)
    assert "synthetic-key" not in result.stdout
    assert not service.get("command")
    assert service["entrypoint"] == [
        "python", "-m", "backend.src.voice_gateway.knowledge.local_index",
        "/vault", "--vault-name", index_env["ZATEYA_INDEX_NAME"],
        "--db", "/data/index/index.sqlite",
    ]

    assert len(service["volumes"]) == 2
    mounts = {mount["target"]: mount for mount in service["volumes"]}
    assert set(mounts) == {"/vault", "/data/index"}
    vault, index = mounts["/vault"], mounts["/data/index"]
    assert vault["type"] == "bind"
    assert vault["source"] == index_env["ZATEYA_INDEX_VAULT"]
    assert vault["target"] == "/vault"
    assert vault["read_only"] is True
    # Older Compose versions omit false values from normalized bind options.
    source = yaml.safe_load(COMPOSE.read_text())
    source_mounts = {mount["target"]: mount for mount in source["services"]["index"]["volumes"]}
    assert source_mounts["/vault"]["bind"]["create_host_path"] is False
    assert vault.get("bind", {}).get("create_host_path", False) is False
    assert index["type"] == "volume"
    assert index["source"] == "index-data"
    assert index["target"] == "/data/index"
    assert not index.get("read_only")
    assert not index.get("volume", {}).get("nocopy")
    assert set(config["volumes"]) == {"index-data"}
    assert config["volumes"]["index-data"]["name"] == "test-index_index-data"
    assert not config["volumes"]["index-data"].get("external")


@pytest.mark.parametrize("missing_variable", ["ZATEYA_INDEX_VAULT", "ZATEYA_INDEX_NAME"])
def test_index_compose_requires_explicit_vault_path_and_name(index_env, missing_variable):
    del index_env[missing_variable]
    result = compose_config(index_env)
    assert result.returncode != 0
    assert missing_variable in result.stderr
