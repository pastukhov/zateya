from concurrent.futures import ThreadPoolExecutor
import json

import httpx
import pytest

from .audit_state import AuditState
from .audit_client import Client


@pytest.fixture
def paths(tmp_path):
    vault = tmp_path / 'vault'
    state = tmp_path / 'state'
    vault.mkdir()
    state.mkdir()
    return vault, state


def response(result=None):
    return httpx.Response(200, json=dict(status='completed',
        usage=dict(input_tokens=200, output_tokens=20, total_tokens=220),
        output=[dict(type='message', role='assistant', status='completed',
                     content=[dict(type='output_text', text=json.dumps(result or {'ok': True}))])]))


def validate(result):
    if result != {'ok': True}:
        raise ValueError('bad result')


def call(client, value=1):
    return client.call('extract', 'gpt-5.4-mini', 'instructions', {'value': value}, {}, validate)


def test_migration_and_cache(paths):
    vault, state = paths
    with AuditState(vault, state / 'semantic.sqlite') as state_db:
        state_db.db.execute('CREATE TABLE charges (reserved INTEGER, actual INTEGER)')
        state_db.db.execute('INSERT INTO charges VALUES (200000000, NULL)')
    calls = []
    def respond(request):
        calls.append(request)
        body = json.loads(request.content)
        assert not body['store']
        assert body['reasoning']['effort'] == 'low'
        assert body['text']['format']['strict']
        assert body['max_output_tokens'] == 8192
        return response()
    with Client(vault, state, 'key', httpx.MockTransport(respond)) as client:
        assert 'budget' not in client.snapshot()
        with ThreadPoolExecutor(max_workers=5) as executor:
            assert list(executor.map(lambda value: call(client), range(5))) == [{'ok': True}] * 5
        assert client.snapshot()['cached'] == 4
        assert client.snapshot()['requests'] == 1
        assert call(client, 2) == {'ok': True}
        assert client.snapshot()['input_tokens'] == 400
    with Client(vault, state, 'key', httpx.MockTransport(respond)) as client:
        assert call(client) == {'ok': True}
        assert client.cache.db.execute('SELECT * FROM charges').fetchall() == [(200000000, None)]
        assert client.snapshot()['requests'] == 0
    assert len(calls) == 2


def test_unknown_stops(paths):
    with Client(*paths, 'key', httpx.MockTransport(lambda req: httpx.Response(403))) as client:
        for value in (1, 2):
            with pytest.raises(ValueError, match='request_failed'):
                call(client, value)
        assert client.snapshot()['requests'] == 1
        assert client.snapshot()['unknown_usage_requests'] == 1
        assert 'budget' not in client.snapshot()


def test_invalid_result_records_usage(paths):
    with Client(*paths, 'key', httpx.MockTransport(lambda req: response({'bad': True}))) as client:
        with pytest.raises(ValueError, match='invalid_response'):
            call(client)
        assert client.snapshot()['output_tokens'] == 20
        assert client.snapshot()['unknown_usage_requests'] == 0


def test_missing_usage_does_not_discard_valid_result(paths):
    data = response().json()
    del data['usage']
    with Client(*paths, 'key', httpx.MockTransport(lambda req: httpx.Response(200, json=data))) as client:
        assert call(client) == call(client) == {'ok': True}
        assert client.snapshot()['unknown_usage_requests'] == 1
        assert client.snapshot()['cached'] == 1


def test_concurrent_runs_blocked(paths):
    with Client(*paths, 'key'):
        with pytest.raises(ValueError, match='audit_state_unavailable'):
            with Client(*paths, 'key'):
                pytest.fail('unexpected second client')


def test_provider_limit_stops_run_without_automatic_retry(paths):
    calls = []

    def denied(request):
        calls.append(request)
        return httpx.Response(429, json={"error": {"code": "api_key_spend_limit_exceeded"}})

    with Client(*paths, 'key', httpx.MockTransport(denied)) as client:
        for i in range(2):
            with pytest.raises(ValueError, match="request_failed"):
                call(client, i)
        assert len(calls) == 1
