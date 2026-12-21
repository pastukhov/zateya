import os
import json
import subprocess
from pathlib import Path

import yaml


COMPOSE = Path(__file__).resolve().parents[1] / "docker-compose.yml"


def test_worker_compose_is_isolated(tmp_path):
    result = subprocess.run(
        [
            "docker", "compose", "--env-file", "/dev/null", "-p", "test-worker",
            "-f", str(COMPOSE), "config", "--format", "json",
        ],
        env={
            "PATH": os.environ["PATH"],
            "HOME": str(tmp_path),
            "ZATEYA_UID": "1234",
            "ZATEYA_GID": "2345",
            "LLM_API_KEY": "synthetic-key",
        },
        text=True,
        capture_output=True,
        timeout=30,
        check=True,
    )
    config = json.loads(result.stdout)
    backend = config["services"]["backend"]
    worker = config["services"]["knowledge-worker"]
    assert worker["image"] == backend["image"] == "zateya-voice-gateway:latest"
    assert worker["pull_policy"] == "never"
    assert worker["network_mode"] == "none"
    assert worker["read_only"] is True
    assert worker["init"] is True
    assert worker["user"] == backend["user"] == "1234:2345"
    assert worker["cap_drop"] == ["ALL"]
    assert worker["security_opt"] == ["no-new-privileges:true"]
    assert worker["environment"] == {"ZATEYA_INDEX_NAME": "obsidian"}
    assert worker["tmpfs"] == ["/tmp:rw,noexec,nosuid,nodev,size=64m,mode=1777"]
    assert worker["restart"] == "unless-stopped"
    assert float(worker["cpus"]) == 0.5
    assert int(worker["mem_limit"]) == 512 * 1024 * 1024
    for key in (
        "build", "env_file", "ports", "networks",
        "privileged", "devices", "cap_add", "depends_on", "profiles",
        "volumes_from", "secrets",
    ):
        assert not worker.get(key)
    assert "synthetic-key" not in json.dumps(worker)
    prefix = ["python", "-m", "backend.src.voice_gateway.knowledge.worker"]
    assert worker["command"] == [*prefix, "run"]
    assert worker["healthcheck"]["test"] == ["CMD", *prefix, "health"]

    assert len(worker["volumes"]) == 2
    mounts = {mount["target"]: mount for mount in worker["volumes"]}
    assert set(mounts) == {"/vault", "/data/index"}
    vault, index = mounts["/vault"], mounts["/data/index"]
    assert vault["type"] == "bind"
    assert Path(vault["source"]) == COMPOSE.parent / "data/obsidian"
    assert vault["read_only"] is True
    # Compose versions differ in whether the normalized form includes false.
    source = yaml.safe_load(COMPOSE.read_text())
    assert source["services"]["knowledge-worker"]["volumes"][0]["bind"]["create_host_path"] is False
    assert index["type"] == "volume"
    assert index["source"] == "knowledge-index"
    assert not index.get("read_only")
    assert set(config["volumes"]) == {"knowledge-index"}
