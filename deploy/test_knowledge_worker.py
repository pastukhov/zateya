import os
import json
import subprocess
from pathlib import Path

import yaml


COMPOSE = Path(__file__).resolve().parents[1] / "docker-compose.yml"


def test_worker_compose_is_isolated(tmp_path):
    result = subprocess.run(
        [
            "docker", "compose", "--env-file", "/dev/null", "--profile", "alice", "--profile", "semantic", "-p", "test-worker",
            "-f", str(COMPOSE), "config", "--format", "json",
        ],
        env={
            "PATH": os.environ["PATH"],
            "HOME": str(tmp_path),
            "ZATEYA_UID": "1234",
            "ZATEYA_GID": "2345",
            "LLM_API_KEY": "synthetic-key",
            "ZATEYA_PG_BACKEND_PASSWORD": "x" * 64, "ZATEYA_PG_SEMANTIC_PASSWORD": "z" * 64,
            "ZATEYA_PG_WORKER_A": "a" * 32, "ZATEYA_PG_WORKER_B": "b" * 32,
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
    assert worker["environment"] == {"TMPDIR": "/tmp", "ZATEYA_INDEX_NAME": "obsidian", "ZATEYA_PG_ROLE": "worker",
                                     "ZATEYA_PG_WORKER_PASSWORD": "a" * 32 + "b" * 32}
    for service_name in ("backend", "knowledge-worker", "knowledge-semantic", "alice-proxy"):
        service = config["services"][service_name]
        assert service["read_only"] is True
        assert service["tmpfs"] == ["/tmp:rw,noexec,nosuid,nodev,size=64m,mode=1777"]
        assert service["environment"]["TMPDIR"] == "/tmp"
    semantic = config["services"]["knowledge-semantic"]
    assert semantic["environment"] == {
        "ZATEYA_PG_SEMANTIC_PASSWORD": "z" * 64, "ZATEYA_PG_WORKER_B": "b" * 32,
        "ZATEYA_PG_ROLE": "semantic", "TMPDIR": "/tmp", "ZATEYA_INDEX_NAME": "obsidian", "ZATEYA_AUDIT_OPENAI_KEY": "", "VOICE_BIND_PORT": "8080",
    }
    proxy_environment = config["services"]["alice-proxy"]["environment"]
    # Compose versions differ in whether the normalized form escapes $.
    assert proxy_environment["NGINX_ENVSUBST_FILTER"] in ("^VOICE_BIND_PORT$", "^VOICE_BIND_PORT$$")
    assert set(proxy_environment) == {"TMPDIR", "VOICE_BIND_PORT", "NGINX_ENVSUBST_FILTER"}
    assert proxy_environment["VOICE_BIND_PORT"] == "8080"
    assert worker["restart"] == "unless-stopped"
    assert float(worker["cpus"]) == 0.5
    assert int(worker["mem_limit"]) == 512 * 1024 * 1024
    for key in (
        "build", "env_file", "ports", "networks",
        "privileged", "devices", "cap_add", "profiles",
        "volumes_from", "secrets",
    ):
        assert not worker.get(key)
    assert "synthetic-key" not in json.dumps(worker)
    prefix = ["python", "-m", "backend.src.voice_gateway.knowledge.worker"]
    assert worker["command"] == [*prefix, "run", "--interval", "60"]
    assert worker["healthcheck"]["test"] == ["CMD", *prefix, "health", "--interval", "60"]

    assert len(worker["volumes"]) == 3
    mounts = {mount["target"]: mount for mount in worker["volumes"]}
    assert set(mounts) == {"/vault", "/data/index", "/pg/socket"}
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
    pg = config["services"]["postgres"]
    assert pg["network_mode"] == "none" and pg["read_only"]
    assert pg["user"] == "postgres" and pg["image"] == backend["image"]
    assert not pg.get("ports") and pg["cap_drop"] == ["ALL"]
    assert set(config["volumes"]) == {"knowledge-index", "review-exchange", "pg-state",
                                     "pg-socket", "pg-backup"}
    for service, role in [(backend, "backend"), (worker, "worker"), (semantic, "semantic")]:
        assert service["depends_on"]["postgres"]["condition"] == "service_healthy"
        assert service["environment"]["ZATEYA_PG_ROLE"] == role
        assert {v["source"] for v in service["volumes"] if v["source"].startswith("pg-")} == {
            "pg-socket"}
        assert all(v["read_only"] for v in service["volumes"] if v["target"].startswith("/pg/"))
    for role, password in [("backend", "x" * 64), ("worker", "a" * 32 + "b" * 32), ("semantic", "z" * 64)]:
        key = f"ZATEYA_PG_{role.upper()}_PASSWORD"
        assert pg["environment"][key] == password
        for service in (worker, semantic, backend, config["services"]["alice-proxy"]):
            env = service["environment"]
            assert (env.get(key) == password) == (env.get("ZATEYA_PG_ROLE") == role)
    assert not semantic.get("profiles")
    assert semantic["restart"] == "unless-stopped"
    assert semantic["command"][-1].endswith(".live_review")
    for service in (semantic, backend):
        assert any(v["target"] == "/data/review" and v["source"] == "review-exchange"
                   for v in service["volumes"])
    assert all(v["source"] != "knowledge-index" for v in backend["volumes"])
