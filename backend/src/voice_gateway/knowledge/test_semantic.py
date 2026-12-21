from datetime import datetime, timezone
import json
import stat

import httpx
import pytest

from . import semantic, worker_analysis


@pytest.fixture
def scenario(tmp_path, monkeypatch):
    monkeypatch.setattr(semantic, '_EXPIRES', datetime(2099, 1, 1, tzinfo=timezone.utc))
    vault = tmp_path / 'vault'
    state = tmp_path / 'state'
    state.mkdir()
    folder = vault / 'Затея' / 'ideas'
    folder.mkdir(parents=True)
    (folder / 'private-a.md').write_text('Сервер работает ежедневно. [[private-b]]')
    (folder / 'private-b.md').write_text('Сервер выключается ночью.')
    worker_analysis.process(vault, state)
    return vault, state, folder


def test_local(scenario, capsys, monkeypatch):
    vault, state, _ = scenario
    monkeypatch.setenv('ZATEYA_AUDIT_OPENAI_KEY', 'unused')
    assert semantic.main([], vault=vault, state=state) == 0
    out = capsys.readouterr().out
    assert json.loads(out)['selected'] == 1
    assert 'private' not in out
    assert not list(state.glob('semantic*'))


def test_execute(scenario, capsys, monkeypatch):
    vault, state, _ = scenario
    monkeypatch.setenv('ZATEYA_AUDIT_OPENAI_KEY', 'secret-key')
    def respond(request):
        body = json.loads(request.content)
        assert not body['store']
        assert body['model'] == 'gpt-5.4-mini'
        assert 'private-a.md' not in body['input']
        assert 'private-b.md' not in body['input']
        assert request.headers['Authorization'] == 'Bearer secret-key'
        evidence = json.loads(body['input'])
        assert all(sum(map(len, phrases.values())) <= 280 for phrases in evidence.values())
        result = dict(classification='context', reason='Причина', citations={'A': 'A1', 'B': 'B1'})
        return httpx.Response(200, json=dict(status='completed',
            usage=dict(input_tokens=200, output_tokens=20, total_tokens=220),
            output=[dict(type='message', role='assistant', status='completed',
                         content=[dict(type='output_text', text=json.dumps(result))])]))
    assert semantic.main(['--execute'], vault=vault, state=state,
                         transport=httpx.MockTransport(respond)) == 0
    out = capsys.readouterr().out
    assert 'private' not in out and 'secret-key' not in out and 'Причина' not in out
    assert json.loads(out)['classifications']['context'] == 1
    path = state / 'semantic.json'
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    report = json.loads(path.read_text())
    for citation in report['assessments'][0]['citations']:
        assert citation['quote'] in (vault / citation['path']).read_text()
        assert citation['link'].startswith('obsidian://')
    assert (state / 'semantic.sqlite').exists()


def test_source_changed_during_request(scenario):
    vault, state, folder = scenario
    calls = []
    def respond(request):
        calls.append(request)
        (folder / 'private-a.md').write_text('Изменилось')
        result = dict(classification='conflict', reason='Причина', citations={'A': 'A1', 'B': 'B1'})
        return httpx.Response(200, json=dict(status='completed',
            usage=dict(input_tokens=200, output_tokens=20, total_tokens=220),
            output=[dict(type='message', role='assistant', status='completed',
                         content=[dict(type='output_text', text=json.dumps(result))])]))
    summary = semantic.run(vault, state, 5, execute=True, key='key',
                           transport=httpx.MockTransport(respond))
    assert len(calls) == 1
    assert summary['stop_reason'] == 'changed_source'
    assert json.loads((state / 'semantic.json').read_text())['assessments'] == []


def test_failed_request_reserves_budget(scenario):
    vault, state, _ = scenario
    calls = []
    def respond(request):
        calls.append(request)
        return httpx.Response(403, json={'error': 'private'})
    first = semantic.run(vault, state, 5, execute=True, key='key',
                         transport=httpx.MockTransport(respond))
    assert first['stop_reason'] == 'request_failed'
    assert len(calls) == 1
    assert first['budget']['reserved_micro_usd'] > 0
    second = semantic.run(vault, state, 5, execute=True, key='key',
                          transport=httpx.MockTransport(respond))
    assert second['budget']['reserved_micro_usd'] == 2 * first['budget']['reserved_micro_usd']


def test_dedup_and_limit(tmp_path, monkeypatch):
    def page(name, quote):
        return dict(path=name, quote=quote, sha256='hash', link='link')
    items = [
        dict(left=page('a', 'ABC'), right=page('b', 'abc')),
        dict(left=page('a', 'alpha'), right=page('b', 'beta')),
        dict(left=page('c', ' BETA '), right=page('d', 'Alpha')),
        dict(left=page('e', 'c' * 300), right=page('f', 'd' * 300)),
    ]
    def review(vault, state, limit, *, context):
        assert limit == 100 and context
        return dict(candidates=items, truncated=False, pending=0, skipped=0)
    monkeypatch.setattr(semantic, 'review', review)
    result = semantic.select(tmp_path, tmp_path, 5)
    assert len(result['candidates']) == 2
    assert len(result['candidates'][1][0]['content']) == 280
    assert len(semantic.select(tmp_path, tmp_path, 1)['candidates']) == 1
    with pytest.raises(ValueError):
        semantic.select(tmp_path, tmp_path, 6)


def test_budget_exhaustion_and_expiration(scenario, monkeypatch):
    from .audit_budget import Budget

    vault, state, _ = scenario
    with Budget(vault, state / 'semantic.sqlite', 1_000_000, semantic._EXPIRES) as budget:
        reservation, stop = budget.reserve(1_000_000)
        assert not stop
        budget.settle(reservation, 1_000_000)

    def unexpected(request):
        pytest.fail('Request made without available budget')

    kwargs = dict(execute=True, key='key', transport=httpx.MockTransport(unexpected))
    report = semantic.run(vault, state, 5, **kwargs)
    assert report['stop_reason'] == 'budget_exhausted'
    assert report['requests'] == 0
    monkeypatch.setattr(semantic, '_EXPIRES', datetime(2026, 1, 1, tzinfo=timezone.utc))
    report = semantic.run(vault, state, 5, **kwargs)
    assert report['stop_reason'] == 'expired'
    assert report['requests'] == 0


def test_execute_requires_dedicated_key(scenario, capsys, monkeypatch):
    vault, state, _ = scenario
    monkeypatch.delenv('ZATEYA_AUDIT_OPENAI_KEY', raising=False)
    monkeypatch.setenv('OPENAI_API_KEY', 'unrelated-key')
    assert semantic.main(['--execute'], vault=vault, state=state,
                         transport=httpx.MockTransport(lambda req: pytest.fail('unexpected request'))) == 1
    assert json.loads(capsys.readouterr().out)['state'] == 'error'
    assert not list(state.glob('semantic*'))
