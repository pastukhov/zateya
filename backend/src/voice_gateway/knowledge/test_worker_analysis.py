import sqlite3

import pytest

from . import worker_analysis as worker


@pytest.fixture
def scenario(tmp_path):
    vault = tmp_path / 'vault'
    state = tmp_path / 'state'
    state.mkdir()
    scope = vault / 'Затея'
    for name in ('ideas', 'sources', 'wiki', 'builds', 'reports'):
        (scope / name).mkdir(parents=True)
    (scope / 'ideas/a.md').write_text('Обсуждение сервера. [[Затея/wiki/b]]')
    (scope / 'wiki/b.md').write_text('Установка сервера.')
    (scope / 'reports/ignored.md').write_text('Обсуждение сервера.')
    (scope / 'ignored.md').write_text('Обсуждение сервера.')
    return vault, state, scope


def test_process_and_review(scenario):
    vault, state, scope = scenario
    first = worker.process(vault, state)
    assert first['documents'] == first['created'] == first['processed'] == 2
    assert first['pairs'] == 1
    assert worker.process(vault, state)['processed'] == 0
    pair, = worker.review(vault, state, 5)['candidates']
    for page in (pair['left'], pair['right']):
        assert page['quote'] in (vault / page['path']).read_text()
        assert page['link'].startswith('obsidian://open?vault=obsidian')
    (scope / 'wiki/b.md').write_text('Совсем другая тема.')
    assert worker.review(vault, state, 5)['candidates'] == []
    changed = worker.process(vault, state)
    assert changed['updated'] == changed['processed'] == 1
    assert changed['pairs'] == 1  # link persists
    (scope / 'ideas/a.md').unlink()
    assert worker.process(vault, state)['pairs'] == 0


def test_crash_and_partial_scan(scenario, monkeypatch):
    vault, state, scope = scenario
    monkeypatch.setattr(worker, '_JOB_LIMIT', 1)
    first = worker.process(vault, state)
    assert first['pending'] == 1
    with monkeypatch.context() as patch:
        def fail(*_):
            raise RuntimeError('interrupted')
        patch.setattr(worker, '_score', fail)
        with pytest.raises(ValueError):
            worker.process(vault, state)
    assert worker.process(vault, state)['pending'] == 0
    assert worker.process(vault, state)['processed'] == 0
    with monkeypatch.context() as patch:
        patch.setattr(worker, '_FILE_LIMIT', 1)
        result = worker.process(vault, state)
        assert result['truncated']
        assert result['pairs'] == 0
        assert worker.review(vault, state, 5)['candidates'] == []
    assert worker.process(vault, state)['processed'] == 0
    assert worker.process(vault, state)['pairs'] == 1


def test_version_and_rename_invalidate_only_affected_work(scenario, monkeypatch):
    vault, state, scope = scenario
    worker.process(vault, state)
    (scope / 'ideas/a.md').rename(scope / 'ideas/c.md')
    result = worker.process(vault, state)
    assert result['created'] == result['deleted'] == result['processed'] == 1
    assert worker.review(vault, state, 1)['candidates'][0]['left']['path'].endswith('/c.md')
    monkeypatch.setattr(worker, '_VERSION', 2)
    assert worker.process(vault, state)['processed'] == 2
    assert worker.process(vault, state)['processed'] == 0
    with sqlite3.connect(state / 'index.sqlite') as db:
        assert db.execute('SELECT DISTINCT version FROM jobs').fetchall() == [(2,)]


@pytest.mark.parametrize('bad', [('..',), ('../ideas',), ('/tmp',), ('wiki', 'wiki'), (), 'ideas'])
def test_roots_do_not_escape_or_duplicate(scenario, bad):
    vault, state, _ = scenario
    with pytest.raises(ValueError):
        worker.run_index(vault, 'Затея', state / 'index.sqlite', roots=bad)


@pytest.mark.parametrize('name', ['workshop', 'fieldwork'])
def test_known_pairs_appear_in_top_ten_without_model(tmp_path, name):
    from .audit_fixtures import DATASETS

    vault, state = tmp_path / 'vault', tmp_path / 'state'
    folder = vault / 'Затея/ideas'
    folder.mkdir(parents=True)
    state.mkdir()
    dataset = DATASETS[name]
    for path, text in dataset['notes'].items():
        (folder / path).write_text(text)
    assert [worker.process(vault, state)['pending'] for _ in range(3)] == [26, 6, 0]
    review = worker.review(vault, state, 10)
    hits = set()
    for pair in review['candidates']:
        paths = []
        for side in ('left', 'right'):
            page = pair[side]
            path = vault / page['path']
            assert page['quote'] in path.read_text()
            paths.append(path.name)
        hits.add(frozenset(paths))
    assert {frozenset(pair) for pair in dataset['conflicts']} <= hits
