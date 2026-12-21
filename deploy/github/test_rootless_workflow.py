"""Contracts for the isolated production runner and the user service."""
from pathlib import Path

import yaml


HERE = Path(__file__).parent
ROOT = HERE.parents[1]


def test_deploy_runs_tested_checkout_without_privileged_helper():
    workflow = yaml.safe_load((ROOT / ".github/workflows/deploy.yml").read_text())
    job = workflow["jobs"]["deploy"]
    assert job["needs"] == "seal"
    assert workflow["jobs"]["seal"]["needs"] == "required-ci"
    assert job["permissions"] == {"contents": "read"}
    assert "github.run_attempt == '1'" in job["if"]
    assert "refs/heads/main" in job["if"]
    checkout = job["steps"][0]
    assert checkout["uses"].startswith("actions/checkout@")
    assert checkout["with"]["ref"] == "${{ github.sha }}"
    assert checkout["with"]["persist-credentials"] is False
    script = "\n".join(step.get("run", "") for step in job["steps"])
    assert "/usr/bin/python3 -I deploy/github/zateya-deploy" in script
    for forbidden in ("sudo", "zateya-apply", "/var/run/docker.sock"):
        assert forbidden not in script


def test_user_service_forces_rootless_socket_and_disables_build():
    unit = (HERE / "zateya-rootless.service").read_text()
    assert "DOCKER_HOST=unix://%t/docker.sock" in unit
    assert "UnsetEnvironment=DOCKER_CONTEXT" in unit
    assert "name=rootless" in unit
    assert "WorkingDirectory=%h/gateway" in unit
    assert "up -d --no-build" in unit
    assert "prepare-data.sh" not in unit
    assert "sudo" not in unit
