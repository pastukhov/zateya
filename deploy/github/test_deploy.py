"""Run the workflow shell against simulated host commands, never real credentials."""

import json
import os
from pathlib import Path
import subprocess

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = (ROOT / '.github/workflows/deploy.yml').read_text()
JOBS = yaml.safe_load(WORKFLOW)['jobs']
STEP = JOBS['deploy']['steps'][0]
KEY = 'ZATEYA_AUDIT_OPENAI_KEY'
SHA = 'c' * 40
BACKEND = 'sha256:' + 'b' * 64
ALICE = 'sha256:' + 'a' * 64
CREDENTIALS = {'LLM_API_KEY', 'VOICE_DEVICE_TOKENS', 'VOICE_API_KEY',
               'ALICE_SKILL_ID', 'ALICE_ALLOWED_YANDEX_ID', KEY}


def test_push_gate():
    assert 'workflow_dispatch' not in WORKFLOW
    assert 'pull_request' not in WORKFLOW
    assert 'branches: [main]' in WORKFLOW
    assert 'cancel-in-progress: false' in WORKFLOW
    assert JOBS['required-ci']['uses'] == './.github/workflows/ci.yml'
    job = JOBS['deploy']
    publish = JOBS['publish']
    assert publish['needs'] == 'required-ci'
    assert publish['runs-on'] == 'ubuntu-24.04'
    assert publish['permissions']['packages'] == 'write'
    assert publish['permissions']['id-token'] == 'write'
    assert 'environment' not in publish
    assert 'publish' in job['needs']
    assert job['permissions']['packages'] == 'read'
    assert 'id-token' not in job['permissions']
    assert 'build backend' not in STEP['run']
    assert 'docker build' not in STEP['run']
    publication = publish['steps'][-1]['run']
    assert 'cosign sign --yes "$image@$digest"' in publication
    assert 'docker push "$image:$GITHUB_SHA"' in publication
    assert 'docker push "$image:main"' in publication
    assert 'secrets.' not in json.dumps(publish)
    subprocess.run(['bash', '-n', '-c', publication], check=True)
    assert job['environment'] == 'zateya-production'
    assert "github.run_attempt == '1'" in job['if']
    assert "needs.required-ci.result == 'success'" in job['if']
    assert 'zateya-apply' not in WORKFLOW
    assert 'ZATEYA_DELIVERY_KEY' not in WORKFLOW
    for name in CREDENTIALS:
        assert STEP['env'][name] == '${{ secrets.' + name + ' }}'


@pytest.mark.parametrize('case', ['first', 'rotate', 'missing', 'stale', 'dirty', 'rollback', 'first_failure',
                                  'bad_signature', 'wrong_digest', 'invalid_digest', 'wrong_id'])
def test_release(tmp_path, case):
    # Every privileged invocation must exactly match a command in the sudo policy.
    policy = (ROOT / 'deploy/github/workflow.sudoers').read_text()
    rules = [line.strip().split(',')[0].replace(r'\:', ':')
             for line in policy.splitlines() if line.strip().startswith('/usr/')]
    (tmp_path / 'allowed').write_text('\n'.join(rules))
    sudo = tmp_path / 'sudo'
    sudo.write_text(r"""#!/usr/bin/python3
import os, sys
from pathlib import Path
args = sys.argv[2:]
cmd = ' '.join(args)
assert sys.argv[1] == '-n' and cmd in Path('allowed').read_text().splitlines(), cmd
with open('log', 'a') as log:
    print(cmd, file=log)
case = os.environ['CASE']
def local(name):
    return Path(Path(name).name)
if 'symbolic-ref' in args:
    print('refs/heads/main')
elif 'status' in args and case == 'dirty':
    print(' M tracked')
elif 'rev-parse' in args:
    print('a'*40 if case == 'stale' else os.environ['DEPLOY_SHA'])
elif 'login' in args:
    assert sys.stdin.read().strip() == 'private-token'
elif 'inspect' in args:
    import json
    role = 'ALICE' if 'alice-proxy' in args[-1] else 'BACKEND'
    digest = os.environ[role + '_DIGEST']
    if 'RepoDigests' in cmd:
        if case == 'wrong_digest' and role == 'ALICE':
            digest = os.environ['BACKEND_DIGEST']
        print(json.dumps([args[-1].split(':')[0] + '@' + digest]), digest)
    else:
        print('sha256:' + 'd'*64 if case == 'wrong_id' and 'image tag' in Path('log').read_text() else digest)
elif '--services' in args:
    print('backend\nalice-proxy')
elif args[0] == '/usr/bin/install':
    local(args[-1]).write_bytes(sys.stdin.buffer.read())
elif args[0] == '/usr/bin/cp':
    local(args[-1]).write_bytes(local(args[-2]).read_bytes())
elif args[0] == '/usr/bin/mv':
    local(args[-2]).replace(local(args[-1]))
elif args[0] == '/usr/bin/ln':
    local(args[-1]).symlink_to(args[-2])
elif args[0] == '/usr/bin/unlink':
    local(args[-1]).unlink()
elif 'restart' in args and case in ('first_failure', 'rollback') and not Path('failed').exists():
    Path('failed').touch()
    sys.exit(1)
""")
    sudo.chmod(0o700)
    cosign = tmp_path / 'cosign'
    cosign.write_text(r"""#!/usr/bin/python3
import os, sys
from pathlib import Path
args = ' '.join(sys.argv[1:])
assert 'verify ' in args
assert 'https://token.actions.githubusercontent.com' in args
assert 'https://github.com/pastukhov/zateya/.github/workflows/deploy.yml@refs/heads/main' in args
assert '--certificate-github-workflow-sha' in args and os.environ['DEPLOY_SHA'] in args
assert (Path(os.environ['DOCKER_CONFIG']) / 'config.json').is_file()
role = 'ALICE' if 'alice-proxy' in args else 'BACKEND'
assert '@' + os.environ[role + '_DIGEST'] in args
with open('log', 'a') as log:
    print('verified', role, file=log)
if role == 'ALICE' and os.environ['CASE'] == 'bad_signature':
    sys.exit(1)
""")
    cosign.chmod(0o700)
    override = tmp_path / 'docker-compose.override.yml'
    if case in ('rotate', 'rollback'):
        override.symlink_to('deploy/github/production.yml')
        for role in ('backend', 'semantic'):
            (tmp_path / f'{role}.json').write_text('old')
    env = {name: "private-$-'#\n" + name for name in STEP['env']}
    env.update(DEPLOY_SHA=SHA, VOICE_API_KEY='', CASE=case, PATH=f"{tmp_path}:/usr/bin:/bin")
    env.update(GHCR_TOKEN='private-token', BACKEND_DIGEST=BACKEND,
               ALICE_DIGEST=ALICE, RUNNER_TEMP=str(tmp_path))
    if case == 'invalid_digest':
        env['ALICE_DIGEST'] = 'latest'
    if case == 'missing':
        env[KEY] = ''
    script = STEP['run'].replace('cd /opt/zateya', 'cd .').replace('/usr/bin/sudo', str(sudo))
    script = script.replace('override=/opt/zateya/', 'override=./')
    script = script.replace('/usr/bin/cosign', str(cosign))
    result = subprocess.run(['bash', '-c', script], cwd=tmp_path, env=env, text=True,
                            capture_output=True, timeout=10)
    assert 'private-' not in result.stderr + result.stdout
    log = (tmp_path / 'log').read_text() if (tmp_path / 'log').exists() else ''
    assert 'private-' not in log
    assert (result.returncode == 0) == (case in ('first', 'rotate')), result.stderr
    if case in ('rollback', 'first_failure', 'wrong_id'):
        for image in ('zateya-voice-gateway', 'zateya-alice-proxy'):
            assert f'image tag {image}:previous {image}:latest' in log
    if case == 'wrong_id':
        assert not override.is_symlink()
        assert 'backend.next /etc/zateya/backend.json' not in log
    elif case in ('first', 'rotate'):
        assert override.is_symlink()
        assert 'health/ready' in log
        assert 'verified BACKEND' in log and 'verified ALICE' in log
        assert 'logout ghcr.io' in log
        assert 'pull ghcr.io/pastukhov/zateya/backend:main' in log
        assert 'pull ghcr.io/pastukhov/zateya/alice-proxy:main' in log
        assert 'image tag' in log
        assert json.loads((tmp_path / 'semantic.json').read_text()) == {KEY: env[KEY]}
        backend = json.loads((tmp_path / 'backend.json').read_text())
        assert backend == {k: env[k] for k in CREDENTIALS - {KEY}}
    elif case == 'rollback':
        assert (tmp_path / 'backend.json').read_text() == (tmp_path / 'semantic.json').read_text() == 'old'
        assert log.count('restart zateya.service') == 2
    elif case == 'first_failure':
        assert not override.is_symlink()
        assert log.count('restart zateya.service') == 2
    else:
        assert 'restart' not in log and 'install' not in log and 'image tag' not in log
        assert 'merge --ff-only' not in log
        if case in ('wrong_digest', 'bad_signature'):
            assert 'verified ALICE' in log


def test_production_compose(tmp_path):
    (tmp_path / 'docker-compose.yml').write_bytes((ROOT / 'docker-compose.yml').read_bytes())
    (tmp_path / 'docker-compose.override.yml').symlink_to(ROOT / 'deploy/github/production.yml')
    services = json.loads(subprocess.check_output(
        ['docker', 'compose', '-p', 'verify', '--profile', 'semantic', '--profile', 'alice', 'config', '--format', 'json'],
        cwd=tmp_path, env={'PATH': os.environ['PATH'], 'HOME': str(tmp_path),
                           KEY: 'stale', 'LLM_API_KEY': 'stale'}))['services']
    assert 'stale' not in json.dumps(services)
    for service in ('alice-proxy', 'backend', 'knowledge-worker', 'knowledge-semantic'):
        assert 'build' not in services[service]
        assert services[service]['pull_policy'] == 'never'
    assert services['alice-proxy']['image'] == 'zateya-alice-proxy:latest'
    for service in ('knowledge-worker', 'knowledge-semantic'):
        assert services[service]['image'] == services['backend']['image']
    for service, role in [('backend', 'backend'), ('knowledge-semantic', 'semantic')]:
        config = services[service]
        assert config['entrypoint'][-1] == role
        assert config['user'] == '1000:1000'
        files = [v for v in config['volumes'] if v['target'] == '/run/zateya.json']
        assert len(files) == 1 and files[0]['read_only']
        assert files[0]['source'] == f'/etc/zateya/{role}.json'
    assert '/etc/zateya/' not in json.dumps(services['knowledge-worker'])
