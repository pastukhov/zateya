from concurrent.futures import ThreadPoolExecutor
import json

import httpx
import pytest

from .audit_budget import Budget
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
    with Budget(vault, state / 'semantic.sqlite', 100_000_000, None) as budget:
        reservation, stop = budget.reserve(3778)
        assert not stop
        budget.settle(reservation, 3778)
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
        assert client.snapshot()['budget']['spent_micro_usd'] == 180929
        with ThreadPoolExecutor(max_workers=5) as executor:
            assert list(executor.map(lambda value: call(client), range(5))) == [{'ok': True}] * 5
        assert client.snapshot()['cached'] == 4
        assert client.snapshot()['requests'] == 1
        assert call(client, 2) == {'ok': True}
        spent = client.snapshot()['budget']['spent_micro_usd']
    with Client(vault, state, 'key', httpx.MockTransport(respond)) as client:
        assert call(client) == {'ok': True}
        assert client.snapshot()['budget']['spent_micro_usd'] == spent
        assert client.snapshot()['requests'] == 0
    assert len(calls) == 2


def test_unknown_stops(paths):
    with Client(*paths, 'key', httpx.MockTransport(lambda req: httpx.Response(403))) as client:
        for value in (1, 2):
            with pytest.raises(ValueError, match='request_failed'):
                call(client, value)
        assert client.snapshot()['requests'] == 1
        assert client.snapshot()['unknown_usage_requests'] == 1
        assert client.snapshot()['budget']['reserved_micro_usd'] > 0


def test_invalid_result_charged(paths):
    with Client(*paths, 'key', httpx.MockTransport(lambda req: response({'bad': True}))) as client:
        with pytest.raises(ValueError, match='invalid_response'):
            call(client)
        assert client.snapshot()['estimated_micro_usd'] == 240
        assert client.snapshot()['unknown_usage_requests'] == 0


def test_exhausted(paths):
    vault, state = paths
    with Budget(vault, state / 'semantic.sqlite', 100_000_000, None) as budget:
        budget.reserve(100_000_000)
    with Client(*paths, 'key', httpx.MockTransport(lambda req: pytest.fail('unexpected request'))) as client:
        with pytest.raises(ValueError, match='budget_exhausted'):
            call(client)
        assert client.snapshot()['requests'] == 0


def test_concurrent_runs_blocked(paths):
    with Client(*paths, 'key'):
        with pytest.raises(ValueError, match='audit_state_unavailable'):
            with Client(*paths, 'key'):
                pytest.fail('unexpected second client')
