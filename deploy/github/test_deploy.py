"""Exercise the delivery workflow against a simulated host and synthetic credentials."""

import base64
import json
import os
from pathlib import Path
import subprocess
import sys

from cryptography.hazmat.primitives.ciphers.aead import AESGCM
import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = (ROOT / '.github/workflows/deploy.yml').read_text()
JOBS = yaml.safe_load(WORKFLOW)['jobs']
KEY = 'ZATEYA_AUDIT_OPENAI_KEY'
SHA = 'c' * 40
BACKEND = 'sha256:' + 'b' * 64
ALICE = 'sha256:' + 'a' * 64
SEQUENCE = '178'
CREDENTIALS = {'LLM_API_KEY', 'VOICE_DEVICE_TOKENS', 'VOICE_API_KEY',
               'ALICE_SKILL_ID', 'ALICE_ALLOWED_YANDEX_ID', KEY}
PG = {f'ZATEYA_PG_{role}_PASSWORD': char * 64
      for role, char in [('BACKEND', 'x'), ('WORKER', 'y'), ('SEMANTIC', 'z')]}
DELIVERY_KEY = bytes(range(32))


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
    seal = JOBS['seal']
    deploy = JOBS['restart']
    assert seal['environment'] == 'zateya-production'
    assert seal['runs-on'] == 'ubuntu-24.04'
    assert 'publish' in seal['needs']
    assert 'seal' in deploy['needs']
    assert deploy['permissions'] == {'packages': 'read'}
    assert 'secrets.' not in json.dumps(deploy)
    for job in (seal, deploy):
        assert "github.run_attempt == '1'" in job['if']
    assert 'zateya-apply' not in WORKFLOW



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


SEAL_STEP = JOBS['seal']['steps'][1]
RESTART_STEP = JOBS['restart']['steps'][0]


def synthetic_environment(tmp_path):
    env = {name: "synthetic-$- '#\n" + name for name in CREDENTIALS}
    env.update(PG)
    env.update(DEPLOY_SHA=SHA, DEPLOY_SEQUENCE=SEQUENCE, BACKEND_DIGEST=BACKEND,
               ALICE_DIGEST=ALICE, VOICE_API_KEY='', GITHUB_OUTPUT=str(tmp_path / 'output'),
               ZATEYA_DELIVERY_KEY=base64.b64encode(DELIVERY_KEY).decode())
    return env


def seal(tmp_path, env):
    script = SEAL_STEP['run'].replace('/usr/bin/python3', sys.executable)
    result = subprocess.run(['bash', '-c', script], cwd=tmp_path, env=env,
                            capture_output=True, text=True, timeout=10)
    assert 'synthetic-' not in result.stdout + result.stderr
    assert env['ZATEYA_DELIVERY_KEY'] not in result.stdout + result.stderr
    return result


def test_seal(tmp_path):
    env = synthetic_environment(tmp_path)
    for key in CREDENTIALS | PG.keys() | {'ZATEYA_DELIVERY_KEY'}:
        assert SEAL_STEP['env'][key] == '${{ secrets.' + key + ' }}'
    assert SEAL_STEP['env']['DEPLOY_SEQUENCE'] == '${{ github.run_number }}'
    result = seal(tmp_path, env)
    assert result.returncode == 0, result.stderr
    envelope = (tmp_path / 'output').read_text().strip().removeprefix('envelope=')
    raw = base64.b64decode(envelope, validate=True)
    payload = json.loads(AESGCM(DELIVERY_KEY).decrypt(raw[:12], raw[12:], b'zateya-release-v2'))
    assert payload == {
        'sha': SHA, 'sequence': int(SEQUENCE), 'backend_digest': BACKEND, 'alice_digest': ALICE,
        'backend': {key: env[key] for key in CREDENTIALS - {KEY}} | {
            'ZATEYA_PG_BACKEND_PASSWORD': 'x' * 64, 'ZATEYA_PG_WORKER_A': 'y' * 32},
        'semantic': {KEY: env[KEY], 'ZATEYA_PG_SEMANTIC_PASSWORD': 'z' * 64,
                     'ZATEYA_PG_WORKER_B': 'y' * 32},
    }
    assert seal(tmp_path, env).returncode == 0
    assert (tmp_path / 'output').read_text().splitlines()[0] != (tmp_path / 'output').read_text().splitlines()[1]


@pytest.mark.parametrize('name,value', [(KEY, ''), ('ZATEYA_PG_BACKEND_PASSWORD', ''),
                                        ('ZATEYA_PG_WORKER_PASSWORD', 'short'),
                                        ('ZATEYA_PG_SEMANTIC_PASSWORD', 'x' * 64), ('DEPLOY_SHA', 'bad'), ('DEPLOY_SEQUENCE', '0'),
                                        ('BACKEND_DIGEST', 'latest'), ('ALICE_DIGEST', 'wrong'),
                                        ('ZATEYA_DELIVERY_KEY', 'invalid')])
def test_invalid_seal(tmp_path, name, value):
    env = synthetic_environment(tmp_path)
    env[name] = value
    assert seal(tmp_path, env).returncode != 0
    assert not (tmp_path / 'output').exists()


@pytest.mark.parametrize('case', ['success', 'stale_receipt', 'restart_failed', 'missing_inbox',
                                  'symlink_inbox', 'invalid_envelope', 'invalid_token', 'invalid_sha',
                                  'invalid_sequence'])
def test_restart_request(tmp_path, case):
    inbox = tmp_path / 'inbox'
    if case == 'symlink_inbox':
        target = tmp_path / 'target'
        target.touch()
        inbox.symlink_to(target)
    elif case != 'missing_inbox':
        inbox.touch()
    sudo = tmp_path / 'sudo'
    sudo.write_text("""#!/usr/bin/python3
import os, sys
from pathlib import Path
assert sys.argv[1:] == ['-n', '/usr/bin/systemctl', 'restart', 'zateya.service']
assert 'GHCR_TOKEN' not in os.environ and 'ENVELOPE' not in os.environ
assert Path('inbox').read_text() == 'ZW52ZWxvcGU=\\nsynthetic_token\\n'
with open('log', 'a') as stream:
    print('restart', file=stream)
case = os.environ['CASE']
if case == 'restart_failed':
    sys.exit(1)
if case != 'stale_receipt':
    Path('released').write_text(os.environ['DEPLOY_SEQUENCE'] + ' ' + os.environ['DEPLOY_SHA'] + '\\n')
""")
    sudo.chmod(0o700)
    (tmp_path / 'released').write_text('1 ' + 'd' * 40 + '\n')
    env = dict(PATH=f'{tmp_path}:/usr/bin:/bin', CASE=case, DEPLOY_SHA=SHA,
               DEPLOY_SEQUENCE=SEQUENCE, GHCR_TOKEN='synthetic_token', ENVELOPE='ZW52ZWxvcGU=')
    invalid = {
        'invalid_envelope': ('ENVELOPE', 'bad!'), 'invalid_token': ('GHCR_TOKEN', 'bad!'),
        'invalid_sha': ('DEPLOY_SHA', 'bad'), 'invalid_sequence': ('DEPLOY_SEQUENCE', '0'),
    }
    if case in invalid:
        key, value = invalid[case]
        env[key] = value
    script = RESTART_STEP['run'].replace('/var/lib/zateya-delivery/', str(tmp_path) + '/')
    result = subprocess.run(['bash', '-c', script], cwd=tmp_path, env=env,
                            capture_output=True, text=True, timeout=10)
    assert 'synthetic_token' not in result.stdout + result.stderr
    assert 'ZW52ZWxvcGU=' not in result.stdout + result.stderr
    assert (result.returncode == 0) == (case == 'success'), result.stderr
    log = tmp_path / 'log'
    if case in ('success', 'stale_receipt', 'restart_failed'):
        assert log.read_text() == 'restart\n'
    else:
        assert not log.exists()
        if case == 'symlink_inbox':
            assert target.read_text() == ''
        elif inbox.exists():
            assert inbox.read_text() == ''


def test_production_compose(tmp_path):
    (tmp_path / 'docker-compose.yml').write_bytes((ROOT / 'docker-compose.yml').read_bytes())
    backend = f'ghcr.io/pastukhov/zateya/backend@{BACKEND}'
    alice = f'ghcr.io/pastukhov/zateya/alice-proxy@{ALICE}'
    env = {'PATH': os.environ['PATH'], 'HOME': str(tmp_path),
           'ZATEYA_BACKEND_IMAGE': backend, 'ZATEYA_ALICE_IMAGE': alice,
           KEY: 'synthetic-semantic', 'LLM_API_KEY': 'synthetic-backend'}
    services = json.loads(subprocess.check_output(
        ['docker', 'compose', '-p', 'verify', '--profile', 'semantic', '--profile', 'alice',
         'config', '--format', 'json'], cwd=tmp_path, env=env))['services']
    assert services['alice-proxy']['image'] == alice
    for service in ('backend', 'knowledge-worker', 'knowledge-semantic'):
        assert services[service]['image'] == backend
    assert services['backend']['user'] == '1000:1000'
    assert services['backend']['environment']['ZATEYA_UNIFIED_SPEECH'] == 'true'
    assert services['backend']['environment']['LLM_API_KEY'] == 'synthetic-backend'
    assert services['knowledge-semantic']['environment'][KEY] == 'synthetic-semantic'
    for service in ('knowledge-worker', 'knowledge-semantic', 'alice-proxy'):
        assert 'synthetic-backend' not in json.dumps(services[service])
    for service in ('backend', 'knowledge-worker', 'alice-proxy'):
        assert 'synthetic-semantic' not in json.dumps(services[service])


def unit_source():
    lines = (ROOT / 'deploy/zateya.service').read_text().splitlines()
    # Match the systemd StandardInputText escapes used by this unit.
    source = '\n'.join(line.split('=', 1)[1] for line in lines if line.startswith('StandardInputText='))
    return source.replace(r'\s   ', '    ').replace('\\\\', '\\').replace('%%', '%')


@pytest.mark.parametrize('case', ['success', 'boot', 'replay', 'invalid', 'signature', 'pull', 'unhealthy'])
def test_unit_release(tmp_path, monkeypatch, case):
    env = synthetic_environment(tmp_path)
    assert seal(tmp_path, env).returncode == 0
    packet = (tmp_path / 'output').read_text().strip().split('=', 1)[1]
    if case == 'invalid':
        packet = 'AAAA' + packet[4:]
    monkeypatch.chdir(tmp_path)
    (tmp_path / 'docker-compose.yml').write_bytes((ROOT / 'docker-compose.yml').read_bytes())
    original = (b'COMPOSE_PROFILES=alice\nVOICE_BIND_PORT=9999\nLLM_API_KEY="old"\n'
                b'TTS_INSTRUCTIONS="line one\nLLM_API_KEY=inner\nline three"\n')
    Path('.env').write_bytes(original)
    Path('.env').chmod(0o600)
    Path('key').write_bytes(base64.b64encode(DELIVERY_KEY))
    Path('accepted').write_text('178 1\n' if case == 'replay' else '177 1\n')
    Path('inbox').write_text('' if case == 'boot' else packet + '\nsynthetic_token\n')
    src = (unit_source().replace('/var/lib/zateya-delivery', '.')
           .replace('/etc/zateya-delivery.key', 'key').replace('dir="/run"', 'dir="."')
           .replace('info.st_uid != 0', 'info.st_uid != os.getuid()'))
    code = compile(src, 'zateya.service', 'exec')
    real = subprocess.check_output
    calls = []

    def simulate(args, **kwargs):
        calls.append(args)
        if args[0] == 'git':
            if 'symbolic-ref' in args:
                return b'refs/heads/main'
            if 'rev-parse' in args:
                return SHA.encode()
        if args[0] == 'cosign':
            assert '--certificate-github-workflow-sha' in args and SHA in args
            assert args[-1].endswith(('@' + BACKEND, '@' + ALICE))
            assert Path(os.environ['DOCKER_CONFIG'], 'config.json').exists()
            if case == 'signature':
                raise ValueError()
        if args[:2] == ('docker', 'pull') and case == 'pull':
            raise ValueError()
        if 'config' in args:
            return real(args, env={'PATH': os.environ['PATH'], 'HOME': str(tmp_path),
                                   'COMPOSE_PROJECT_NAME': 'test-zateya'}, **kwargs)
        if 'up' in args:
            assert '--no-build' in args and 'never' in args
            if case == 'unhealthy' and Path('.env').read_bytes() != original:
                raise ValueError()
        return b''

    monkeypatch.delenv('DOCKER_CONFIG', raising=False)
    monkeypatch.setattr(subprocess, 'check_output', simulate)
    exec(code, {})
    assert not Path('inbox').read_bytes()
    assert any('up' in args for args in calls)
    if case == 'success':
        assert Path('released').read_text().strip() == SEQUENCE + ' ' + SHA
        assert Path('accepted').read_text().strip() == '178 1'
        assert 'VOICE_BIND_PORT=9999' in Path('.env').read_text()
        assert 'LLM_API_KEY=inner' in Path('.env').read_text()
        assert Path('.env').stat().st_mode & 0o777 == 0o600
        assert 'synthetic_token' not in Path('.env').read_text()
        assert len([c for c in calls if c[0] == 'cosign']) == 2
        assert len([c for c in calls if c[:2] == ('docker', 'pull')]) == 2
    else:
        assert not Path('released').exists()
        assert Path('.env').read_bytes() == original
        if case != 'unhealthy':
            assert not any('merge' in args for args in calls)
        else:
            assert len([c for c in calls if 'up' in c]) == 2


@pytest.mark.parametrize("failure", [subprocess.CalledProcessError(1, "pull"), subprocess.TimeoutExpired("pull", 660)])
def test_pull_deadline_and_retry(monkeypatch, failure):
    namespace = {}
    exec(unit_source().split("info = env.lstat()")[0], namespace)
    now = [0]
    calls = []
    def fetch(args, **kw):
        calls.append((args, kw['timeout']))
        now[0] += 420
        if len(calls) == 1:
            raise failure
        return b''
    monkeypatch.setattr(subprocess, 'check_output', fetch)
    monkeypatch.setattr(namespace['time'], 'monotonic', lambda: now[0])
    monkeypatch.setattr(namespace['time'], 'sleep', lambda delay: now.__setitem__(0, now[0]+delay))
    namespace['pull']('backend', 'image', 840)
    assert len(calls) == 2 and calls[0][1] > 360
    assert 0 < calls[1][1] <= 420
    with pytest.raises(subprocess.TimeoutExpired):
        namespace['pull']('alice', 'second', 840)
    assert len(calls) == 2
