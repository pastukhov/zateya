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


def test_push_gate():
    assert 'workflow_dispatch' not in WORKFLOW
    assert 'pull_request' not in WORKFLOW
    assert 'branches: [main]' in WORKFLOW
    assert 'cancel-in-progress: false' in WORKFLOW
    assert JOBS['required-ci']['uses'] == './.github/workflows/ci.yml'
    job = JOBS['deploy']
    assert job['needs'] == 'required-ci'
    assert job['environment'] == 'zateya-production'
    assert "github.run_attempt == '1'" in job['if']
    assert "needs.required-ci.result == 'success'" in job['if']
    assert 'zateya-apply' not in WORKFLOW
    assert 'ZATEYA_DELIVERY_KEY' not in WORKFLOW
    for name, value in STEP['env'].items():
        if name != 'DEPLOY_SHA':
            assert value == '${{ secrets.' + name + ' }}'


@pytest.mark.parametrize('case', ['first', 'rotate', 'missing', 'stale', 'dirty', 'rollback', 'first_failure'])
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
    override = tmp_path / 'docker-compose.override.yml'
    if case in ('rotate', 'rollback'):
        override.symlink_to('deploy/github/production.yml')
        for role in ('backend', 'semantic'):
            (tmp_path / f'{role}.json').write_text('old')
    env = {name: "private-$-'#\n" + name for name in STEP['env']}
    env.update(DEPLOY_SHA=SHA, VOICE_API_KEY='', CASE=case, PATH=f"{tmp_path}:/usr/bin:/bin")
    if case == 'missing':
        env[KEY] = ''
    script = STEP['run'].replace('cd /opt/zateya', 'cd .').replace('/usr/bin/sudo', str(sudo))
    script = script.replace('override=/opt/zateya/', 'override=./')
    result = subprocess.run(['bash', '-c', script], cwd=tmp_path, env=env, text=True,
                            capture_output=True, timeout=10)
    assert 'private-' not in result.stderr + result.stdout
    log = (tmp_path / 'log').read_text()
    assert 'private-' not in log
    assert (result.returncode == 0) == (case in ('first', 'rotate')), result.stderr
    if case in ('first', 'rotate'):
        assert override.is_symlink()
        assert 'health/ready' in log
        assert json.loads((tmp_path / 'semantic.json').read_text()) == {KEY: env[KEY]}
        backend = json.loads((tmp_path / 'backend.json').read_text())
        assert backend == {k: env[k] for k in STEP['env'] if k not in ('DEPLOY_SHA', KEY)}
    elif case == 'rollback':
        assert (tmp_path / 'backend.json').read_text() == (tmp_path / 'semantic.json').read_text() == 'old'
        assert log.count('restart zateya.service') == 2
    elif case == 'first_failure':
        assert not override.is_symlink()
        assert log.count('restart zateya.service') == 2
    else:
        assert 'restart' not in log and 'install' not in log


def test_production_compose(tmp_path):
    (tmp_path / 'docker-compose.yml').write_bytes((ROOT / 'docker-compose.yml').read_bytes())
    (tmp_path / 'docker-compose.override.yml').symlink_to(ROOT / 'deploy/github/production.yml')
    services = json.loads(subprocess.check_output(
        ['docker', 'compose', '-p', 'verify', '--profile', 'semantic', 'config', '--format', 'json'],
        cwd=tmp_path, env={'PATH': os.environ['PATH'], 'HOME': str(tmp_path),
                           KEY: 'stale', 'LLM_API_KEY': 'stale'}))['services']
    assert 'stale' not in json.dumps(services)
    for service, role in [('backend', 'backend'), ('knowledge-semantic', 'semantic')]:
        config = services[service]
        assert config['entrypoint'][-1] == role
        assert config['user'] == '1000:1000'
        files = [v for v in config['volumes'] if v['target'] == '/run/zateya.json']
        assert len(files) == 1 and files[0]['read_only']
        assert files[0]['source'] == f'/etc/zateya/{role}.json'
    assert '/etc/zateya/' not in json.dumps(services['knowledge-worker'])
