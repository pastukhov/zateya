import json

import httpx
import pytest

from . import semantic, worker_analysis


@pytest.fixture
def scenario(tmp_path, monkeypatch):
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


def test_execute_disabled(scenario, capsys, monkeypatch):
    vault, state, _ = scenario
    monkeypatch.setenv('ZATEYA_AUDIT_OPENAI_KEY', 'secret-key')
    assert semantic.main(['--execute'], vault=vault, state=state,
                         transport=httpx.MockTransport(lambda req: pytest.fail('unexpected request'))) == 1
    assert json.loads(capsys.readouterr().out)['state'] == 'error'
    assert not list(state.glob('semantic*'))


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


def test_execute_requires_dedicated_key(scenario, capsys, monkeypatch):
    vault, state, _ = scenario
    monkeypatch.delenv('ZATEYA_AUDIT_OPENAI_KEY', raising=False)
    monkeypatch.setenv('OPENAI_API_KEY', 'unrelated-key')
    assert semantic.main(['--execute'], vault=vault, state=state,
                         transport=httpx.MockTransport(lambda req: pytest.fail('unexpected request'))) == 1
    assert json.loads(capsys.readouterr().out)['state'] == 'error'
    assert not list(state.glob('semantic*'))
