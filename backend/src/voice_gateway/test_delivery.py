import json
from unittest.mock import Mock

import pytest

from . import delivery


@pytest.fixture
def credentials(tmp_path, monkeypatch):
    path = tmp_path / 'credentials.json'
    monkeypatch.setattr(delivery, 'SECRET_FILE', path)
    return path


@pytest.mark.parametrize('role', delivery.ROLE_KEYS)
def test_service_exec(role, credentials, monkeypatch):
    values = {key: 'synthetic secret $!\n' for key in delivery.ROLE_KEYS[role]}
    credentials.write_text(json.dumps(values))
    for keys in delivery.ROLE_KEYS.values():
        for key in keys:
            monkeypatch.setenv(key, 'old')
    monkeypatch.setenv('VOICE_BIND_PORT', '9000')
    execute = Mock()
    monkeypatch.setattr(delivery.os, 'execve', execute)
    arguments = [] if role == 'backend' else ['--execute', '--limit', '5']
    delivery.main([role, *arguments])
    _, command, env = execute.call_args.args
    assert command == delivery.service_command(role, arguments)
    for keys in delivery.ROLE_KEYS.values():
        for key in keys:
            assert env.get(key) == values.get(key)
    if role == 'backend':
        assert command[-2:] == ['--port', '9000']
    else:
        assert command[-3:] == ['--execute', '--limit', '5']


@pytest.mark.parametrize('content', [
    '{}', '[]', 'invalid secret', '{"ZATEYA_AUDIT_OPENAI_KEY": 3}',
    '{"ZATEYA_AUDIT_OPENAI_KEY": ""}',
    '{"ZATEYA_AUDIT_OPENAI_KEY": "secret", "PATH": "evil"}',
    '{"ZATEYA_AUDIT_OPENAI_KEY": "one", "ZATEYA_AUDIT_OPENAI_KEY": "two"}',
    '{"ZATEYA_AUDIT_OPENAI_KEY": "secret\\u0000"}',
])
def test_invalid_credentials(content, credentials, monkeypatch, capsys):
    credentials.write_text(content)
    execute = Mock()
    monkeypatch.setattr(delivery.os, 'execve', execute)
    assert delivery.main(['semantic', '--execute', '--limit', '5']) == 1
    execute.assert_not_called()
    assert capsys.readouterr().err == 'Unable to start production service.\n'


def test_empty_voice_key_allowed(credentials):
    values = {key: 'synthetic' for key in delivery.ROLE_KEYS['backend']}
    values['VOICE_API_KEY'] = ''
    credentials.write_text(json.dumps(values))
    assert delivery.load_credentials('backend', credentials) == values


def test_no_arbitrary_command(monkeypatch):
    execute = Mock()
    monkeypatch.setattr(delivery.os, 'execve', execute)
    assert delivery.main(['backend', 'sh']) == 1
    execute.assert_not_called()


def test_readiness(monkeypatch):
    from unittest.mock import MagicMock

    monkeypatch.setenv('VOICE_BIND_PORT', '8080')
    request = MagicMock()
    response = request.return_value.__enter__.return_value
    response.status = 200
    monkeypatch.setattr(delivery.urllib.request, 'urlopen', request)
    assert delivery.main(['health']) == 0
    request.assert_called_once_with('http://127.0.0.1:8080/health/ready', timeout=4)
    request.side_effect = OSError('synthetic failure')
    assert delivery.main(['health']) == 1


def test_semantic_dry_run_without_file(credentials, monkeypatch):
    monkeypatch.setenv('ZATEYA_AUDIT_OPENAI_KEY', 'old')
    execute = Mock()
    monkeypatch.setattr(delivery.os, 'execve', execute)
    delivery.main(['semantic'])
    _, command, env = execute.call_args.args
    assert command[-1] == 'backend.src.voice_gateway.knowledge.semantic'
    assert 'ZATEYA_AUDIT_OPENAI_KEY' not in env


@pytest.mark.parametrize('arguments', [['--execute'], ['--execute', '--limit', '6'], ['sh']])
def test_invalid_semantic_arguments(arguments, monkeypatch):
    execute = Mock()
    monkeypatch.setattr(delivery.os, 'execve', execute)
    assert delivery.main(['semantic', *arguments]) == 1
    execute.assert_not_called()
