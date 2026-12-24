import json
from pathlib import Path
import sqlite3

import httpx
import pytest

from . import full_audit, worker_analysis


@pytest.fixture
def scenario(tmp_path):
    vault, state = tmp_path / 'vault', tmp_path / 'index'
    folder = vault / 'Затея' / 'ideas'
    folder.mkdir(parents=True)
    state.mkdir()
    for name, value in [('private-a', 'закрыты'), ('private-b', 'открыты')]:
        (folder / f'{name}.md').write_text(f'---\ntitle: SecretTitle\n---\nВорота дома {value}.\nAPI_KEY=not_for_model')
    worker_analysis.process(vault, state)
    return vault, state, folder


def successful(request):
    body = json.loads(request.content)
    assert 'private-' not in body['input'] and 'SecretTitle' not in body['input']
    assert 'not_for_model' not in body['input']
    data = json.loads(body['input'])
    if 'phrases' in data:
        assert len(data['phrases']) == 1
        result = dict(claims=[dict(index=0, entity='ворота', topic='дом', claim=data['phrases'][0]['text'])])
    elif 'claims' in data:
        assert len(data['claims']) == 2
        result = dict(pairs=[dict(left=0, right=1)])
    else:
        assert body['model'] == 'gpt-5.4'
        result = dict(classification='conflict', reason='Разные состояния одних ворот.')
    return httpx.Response(200, json=dict(status='completed',
        usage=dict(input_tokens=200, output_tokens=20, total_tokens=220),
        output=[dict(type='message', role='assistant', status='completed',
                     content=[dict(type='output_text', text=json.dumps(result))])]))


def test_audit_repeat_change_delete(scenario):
    vault, state, folder = scenario
    def execute():
        return full_audit.run(vault, state, execute=True, key='key', transport=httpx.MockTransport(successful))
    assert full_audit.run(vault, state)['documents'] == 2
    assert not (state / 'semantic.sqlite').exists()
    first = execute()
    assert first['requests'] == 4 and first['excluded'] == 2
    assert first['classifications'] == {'conflict': 1}
    assert 'ворота' not in json.dumps(first, ensure_ascii=False)
    report = state / 'knowledge-audit.json'
    assert report.stat().st_mode & 0o777 == 0o600
    for citation in json.loads(report.read_bytes())['assessments'][0]['citations']:
        assert citation['quote'] in (vault / citation['path']).read_text()
        assert citation['link'].startswith('obsidian://')
    again = execute()
    assert again['requests'] == 0 and again['cached'] == 4
    assert first['input_tokens'] == 800 and again['input_tokens'] == 0
    assert 'budget' not in first
    with sqlite3.connect(state / 'model-usage.sqlite') as db:
        assert db.execute('SELECT sum(responses) FROM usage').fetchone() == (4,)
    (folder / 'private-a.md').write_text('Ворота дома заперты.')
    with pytest.raises(ValueError, match='changed_source'):
        execute()
    worker_analysis.process(vault, state)
    changed = execute()
    assert changed['requests'] == 3 and changed['cached'] == 1
    (folder / 'private-b.md').unlink()
    worker_analysis.process(vault, state)
    deleted = execute()
    assert deleted['requests'] == 0 and deleted['candidates'] == 0
    with sqlite3.connect(state / 'semantic.sqlite') as db:
        assert db.execute('select count(*) from audit_claims').fetchone()[0] == 1
        assert db.execute('select count(*) from audit_decisions').fetchone()[0] == 0


def test_inflight_change_no_publication(scenario):
    vault, state, folder = scenario
    def mutate(request):
        if json.loads(request.content)['model'] == 'gpt-5.4':
            (folder / 'private-a.md').write_text('Другой источник.')
        return successful(request)
    result = full_audit.run(vault, state, execute=True, key='key', transport=httpx.MockTransport(mutate))
    assert result['stop_reason'] == 'changed_source'
    assert not (state / 'knowledge-audit.json').exists()


def test_exclude_private_keys_and_bound_phrases():
    from types import SimpleNamespace
    doc = SimpleNamespace(content='-----BEGIN PRIVATE KEY-----\nnever\n-----END PRIVATE KEY-----\n' + 'явно ' * 3000)
    stats = dict(excluded=0)
    chunks = list(full_audit._chunks({'x': doc}, stats))
    assert stats['excluded'] == 1
    assert len(chunks) > 1
    assert all(len(q) <= 600 and q in doc.content and 'never' not in q for _, quotes in chunks for q in quotes)


def test_personal_audit_separate_from_site_visibility(scenario):
    vault, state, folder = scenario
    (folder / 'private-a.md').write_text('---\nprivate: true\n---\nВорота дома закрыты.')
    (folder / 'private-b.md').write_text('---\nai_review: false\n---\nВорота дома открыты.')
    worker_analysis.process(vault, state)
    assert list(full_audit._snapshot(vault, state)) == ['Затея/ideas/private-a.md']
