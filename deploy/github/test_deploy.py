"""Exercise the delivery workflow against a simulated host and synthetic credentials."""

import json
import os
from pathlib import Path
import subprocess

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = (ROOT / '.github/workflows/deploy.yml').read_text()
JOBS = yaml.safe_load(WORKFLOW)['jobs']
KEY = 'ZATEYA_AUDIT_OPENAI_KEY'
SHA = 'c' * 40
BACKEND = 'sha256:' + 'b' * 64
ALICE = 'sha256:' + 'a' * 64
CREDENTIALS = {'LLM_API_KEY', 'VOICE_API_KEY',
               'ALICE_SKILL_ID', 'ALICE_ALLOWED_YANDEX_ID', KEY}
PG = {f'ZATEYA_PG_{role}_PASSWORD': char * 64
      for role, char in [('BACKEND', 'x'), ('WORKER', 'y'), ('SEMANTIC', 'z')]}


def test_push_gate():
    assert 'workflow_dispatch' not in WORKFLOW
    assert 'pull_request' not in WORKFLOW
    assert 'branches: [main]' in WORKFLOW
    assert 'cancel-in-progress: false' in WORKFLOW
    assert JOBS['required-ci']['uses'] == './.github/workflows/ci.yml'
    publish = JOBS['publish']
    assert publish['needs'] == 'required-ci'
    assert publish['runs-on'] == 'ubuntu-24.04'
    assert publish['permissions']['packages'] == 'write'
    assert publish['permissions']['id-token'] == 'write'
    assert 'environment' not in publish
    publication = publish['steps'][-1]['run']
    assert 'cosign sign --yes "$image@$digest"' in publication
    assert 'docker push "$image:$GITHUB_SHA"' in publication
    assert 'docker push "$image:main"' in publication
    assert 'secrets.' not in json.dumps(publish)
    subprocess.run(['bash', '-n', '-c', publication], check=True)
    assert 'cosign verify' in publication
    assert 'certificate-identity' in publication
    deploy = JOBS['restart']
    assert deploy['environment'] == 'zateya-production'
    assert deploy['needs'] == ['required-ci', 'publish']
    assert "github.run_attempt == '1'" in deploy['if']
    assert 'uses' not in deploy['steps'][0]
    assert 'sudo -n /usr/bin/systemctl restart zateya.service' in WORKFLOW
    assert 'ZATEYA_DELIVERY_KEY' not in WORKFLOW
    assert 'secrets.VOICE_DEVICE_TOKENS' not in WORKFLOW
    assert 'VOICE_DEVICE_TOKENS' not in deploy['steps'][0]['env']


@pytest.mark.parametrize('case,expected_delays,expected_status', [
    ('success', [], 0),
    ('retry', [5], 0),
    ('late_success', [5, 15, 30, 60], 0),
    ('exhausted', [5, 15, 30, 60], 7),
    ('denied', [], 3),
    ('near_match', [], 4),
    ('denied_after_retry', [5], 3),
])
def test_registry_push_retry(tmp_path, case, expected_delays, expected_status):
    publication = JOBS['publish']['steps'][-1]['run']
    retry_function = 'push_with_retry() {' + publication.split('push_with_retry() {', 1)[1].split('\n}\n', 1)[0] + '\n}'
    docker = tmp_path / 'docker'
    docker.write_text("""#!/bin/bash
printf '%s\\n' "$*" >> calls
printf 'docker %s\\n' "$*" >> events
attempt=$(wc -l < calls)
if [[ "$CASE" == denied || ( "$CASE" == denied_after_retry && $attempt -gt 1 ) ]]; then
  echo 'denied: permission denied' >&2
  exit 3
fi
if [[ "$CASE" == near_match ]]; then
  echo 'error: unknown blob' >&2
  exit 4
fi
if [[ "$CASE" == exhausted || ( "$CASE" == late_success && $attempt -lt 5 ) ||
      ( ( "$CASE" == retry || "$CASE" == denied_after_retry ) && $attempt -eq 1 ) ]]; then
  echo 'unknown blob' >&2
  exit 7
fi
echo 'pushed'
""")
    docker.chmod(0o700)
    env = dict(os.environ, PATH=f'{tmp_path}:/usr/bin:/bin', CASE=case)
    tag = 'ghcr.io/pastukhov/zateya/backend:' + SHA
    script = retry_function + '\nsleep() { printf "sleep %s\\n" "$1" >> events; }\npush_with_retry docker push "$1"'
    result = subprocess.run(['bash', '-e', '-o', 'pipefail', '-c', script, 'bash', tag],
                            cwd=tmp_path, env=env, capture_output=True, text=True, timeout=10)
    assert result.returncode == expected_status, result.stderr
    assert (tmp_path / 'calls').read_text().splitlines() == ['push ' + tag] * (len(expected_delays) + 1)
    events = ['docker push ' + tag]
    for delay in expected_delays:
        events.extend([f'sleep {delay}', 'docker push ' + tag])
    assert (tmp_path / 'events').read_text().splitlines() == events


def test_single_sudo_permission():
    policy = (ROOT / 'deploy/github/workflow.sudoers').read_text()
    rules = [line.strip() for line in policy.splitlines()
             if line.strip() and not line.lstrip().startswith('#')]
    assert rules == ['zateya-runner ALL=(root) NOPASSWD: NOSETENV: /usr/bin/systemctl restart zateya.service']



def test_unit():
    unit = (ROOT / 'deploy/zateya.service').read_text()
    assert 'StandardInput' not in unit
    assert [line for line in unit.splitlines() if line.startswith('Exec')] == [
        'ExecStart=/usr/bin/docker compose -p zateya -f compose.yml pull',
        'ExecStart=/usr/bin/docker compose -p zateya -f compose.yml up -d --no-build --wait --wait-timeout 180',
    ]


@pytest.mark.parametrize('bad', [None, 'LLM_API_KEY', 'BACKEND_DIGEST', 'ZATEYA_PG_WORKER_PASSWORD'])
def test_release(tmp_path, bad):
    target = tmp_path / '.env'
    original = 'ALICE_CONTEXT_DEVICE_ID=existing\nLLM_API_KEY="old"\n'
    multiline = 'TTS_INSTRUCTIONS="line one\nLLM_API_KEY=inner\nline three"\n'
    original += 'VOICE_DEVICE_TOKENS=' + json.dumps('{"mic":"synthetic-legacy-key"}') + '\n'
    original += multiline
    target.write_text(original)
    target.chmod(0o600)
    env = {name: "synthetic-$HOME- '#\n" + name for name in CREDENTIALS}
    env.update(PG, BACKEND_DIGEST=BACKEND, ALICE_DIGEST=ALICE, VOICE_API_KEY='')
    if bad:
        env[bad] = ''
    script = JOBS['restart']['steps'][0]['run'].replace('/opt/zateya/production/.env', str(target))
    result = subprocess.run(['bash', '-ec', script], env=env, capture_output=True)
    assert b'synthetic' not in result.stdout + result.stderr
    if bad:
        assert result.returncode and target.read_text() == original
        return
    assert result.returncode == 0, result.stderr
    assert multiline in target.read_text()
    assert 'old' not in target.read_text()
    assert 'VOICE_DEVICE_TOKENS' not in target.read_text()
    assert 'synthetic-legacy-key' not in target.read_text()
    cmd = ['docker', 'compose', '--env-file', str(target), '-p', 'zateya', '-f',
           str(ROOT / 'deploy/compose.production.yml'), 'config', '--format', 'json']
    services = json.loads(subprocess.check_output(cmd))['services']
    assert set(services) == {'backend', 'knowledge-worker', 'knowledge-semantic', 'knowledge-review', 'postgres', 'alice-proxy'}
    for name, service in services.items():
        assert 'build' not in service and service['read_only'] and service['healthcheck']
        assert service['user'] in {'1000:1000', '101:101', '100:103'}
        assert service['image'] == 'ghcr.io/pastukhov/zateya/' + (
            'alice-proxy@' + ALICE if name == 'alice-proxy' else 'backend@' + BACKEND)
        values = service.get('environment', {})
        for key in CREDENTIALS | PG.keys():
            expected = {'backend': (CREDENTIALS - {KEY}) | {'ZATEYA_PG_BACKEND_PASSWORD'},
                        'knowledge-review': {KEY, 'ZATEYA_PG_SEMANTIC_PASSWORD'},
                        'knowledge-semantic': {KEY, 'ZATEYA_PG_SEMANTIC_PASSWORD'},
                        'knowledge-worker': {'ZATEYA_PG_WORKER_PASSWORD'},
                        'postgres': PG.keys()}.get(name, set())
            if key in expected:
                assert values[key] in (env[key], env[key].replace('$', '$$'))
            else:
                assert key not in values
    assert services['backend']['environment']['ALICE_CONTEXT_DEVICE_ID'] == 'existing'


def test_only_semantic_uses_lan_macvlan():
    config = yaml.safe_load((ROOT / "deploy/compose.production.yml").read_text())
    semantic = config["services"]["knowledge-semantic"]
    assert config["networks"]["lan_macvlan"]["external"]
    assert set(semantic["networks"]) == {"default", "lan_macvlan"}
    assert semantic["networks"]["lan_macvlan"] == {
        "ipv4_address": "192.168.11.6", "mac_address": "02:42:c0:a8:0b:06"}
    assert "ports" not in semantic
    assert all("lan_macvlan" not in (v.get("networks") or {})
               for k, v in config["services"].items() if k != "knowledge-semantic")


def test_voice_and_background_have_separate_cpu_budgets():
    services = yaml.safe_load((ROOT / "deploy/compose.production.yml").read_text())["services"]
    voice, background = services["knowledge-semantic"], services["knowledge-review"]
    assert "cpus" not in voice and voice["command"][-1] == "--voice-only"
    assert background["command"][-1] == "--background"
    assert background["cpus"] == 0.5
    assert background["network_mode"] == "service:knowledge-semantic"
    assert "networks" not in background
