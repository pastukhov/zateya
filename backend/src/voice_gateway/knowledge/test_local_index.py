"""Local index integration and safety tests using temporary synthetic vaults."""
import hashlib
import json
from pathlib import Path
import sqlite3

import pytest

from . import local_index
from .local_index import main, run_index
from .retrieval import VaultRetrieval


@pytest.fixture
def scenario(tmp_path):
    vault = tmp_path / 'Мой vault'
    scope = vault / 'notes'
    scope.mkdir(parents=True)
    db = tmp_path / 'index.sqlite'
    raw = ('---\ntitle: Лекции\nprivate: metadata-secret\n---\n'
           '# План\n\nЛекция назначена утром.\nУсловие: в зале.\nПроверено: 2026-09-10\n'
           'См. [[Расписание|план]].\n\nСоседний абзац.\n').encode()
    (scope / 'a.md').write_bytes(raw)
    (scope / 'b.md').write_text('# Склад\n\nХранить картон на полке.\n', encoding='utf-8')
    return vault, scope, db, raw


def _index(scenario, **kwargs):
    vault, _, db, _ = scenario
    return run_index(vault, 'notes', db, **kwargs)


def test_create_repeat_search_and_cli(scenario, capsys, monkeypatch):
    vault, scope, db, raw = scenario
    before = {path.relative_to(vault): path.read_bytes() for path in scope.iterdir()}
    assert main([str(vault), '--scope', 'notes', '--db', str(db)]) == 0
    captured = capsys.readouterr()
    report = json.loads(captured.out)
    assert report['created'] == report['documents'] == 2
    assert report['fragments'] == 5
    assert report['coverage']['read_files'] == 2
    assert not report['coverage']['truncated']
    assert 'results' not in report
    assert 'Лекция' not in captured.out
    assert 'metadata-secret' not in captured.out
    assert db.stat().st_mode & 0o777 == 0o600
    indexed = db.read_bytes()
    monkeypatch.setattr(local_index, '_store', lambda *_: pytest.fail('Unchanged file reindexed'))
    report = _index(scenario, query='лекции', limit=1, vault_name='Моя библиотека')
    assert report['reused'] == 2
    assert report['created'] == report['updated'] == report['deleted'] == 0
    assert db.read_bytes() == indexed
    hit, = report['results']
    assert hit['path'] == 'notes/a.md'
    assert hit['title'] == 'Лекции'
    assert hit['sha256'] == hashlib.sha256(raw).hexdigest()
    assert hit['paragraph'] == 2
    assert hit['premise'] == 'в зале.'
    assert hit['verified_on'] == '2026-09-10'
    assert hit['links'] == ['Расписание']
    assert hit['before'] + hit['quote'] + hit['after'] in raw.decode()
    assert hit['link'] == 'obsidian://open?vault=%D0%9C%D0%BE%D1%8F%20%D0%B1%D0%B8%D0%B1%D0%BB%D0%B8%D0%BE%D1%82%D0%B5%D0%BA%D0%B0&file=notes%2Fa'
    assert report['search']['returned_fragments'] == 1
    assert report['search']['truncated']
    assert not _index(scenario, query='metadata-secret')['results']
    assert {path.relative_to(vault): path.read_bytes() for path in scope.iterdir()} == before
    retrieval = VaultRetrieval(vault).search('лекции')
    assert hit['path'] in {page['path'] for page in retrieval['retrieved_pages']}


def test_neighbor_change_rename_delete_and_identical_files(scenario):
    _, scope, _, raw = scenario
    first = _index(scenario, query='лекция', limit=1)['results'][0]
    (scope / 'a.md').write_bytes(raw.replace('Соседний абзац.'.encode(), 'Новый соседний абзац.'.encode()))
    changed = _index(scenario, query='лекция', limit=1)
    assert changed['updated'] == changed['reused'] == 1
    hit = changed['results'][0]
    assert hit['quote'] == first['quote']
    assert hit['sha256'] != first['sha256']
    assert 'Новый соседний абзац.' in hit['after']
    (scope / 'a.md').rename(scope / 'renamed.md')
    (scope / 'copy.md').write_bytes((scope / 'renamed.md').read_bytes())
    (scope / 'b.md').unlink()
    report = _index(scenario, query='лекция')
    assert report['created'] == report['deleted'] == report['documents'] == 2
    matches = {item['path']: item['sha256'] for item in report['results']}
    assert matches == {'notes/copy.md': hit['sha256'], 'notes/renamed.md': hit['sha256']}
    assert all(item['link'].startswith('obsidian://open?vault=%D0%9C%D0%BE%D0%B9%20vault&') for item in report['results'])
    (scope / 'copy.md').unlink()
    (scope / 'renamed.md').unlink()
    empty = _index(scenario, query='лекция')
    assert empty['deleted'] == 2
    assert empty['documents'] == empty['fragments'] == 0
    assert empty['results'] == []


def test_partial_scan_preserves_but_does_not_return_unseen_or_invalid_sources(scenario):
    _, scope, _, _ = scenario
    _index(scenario)
    limited = _index(scenario, query='картон', max_files=1)
    assert limited['coverage']['truncated']
    assert limited['coverage']['skip_reasons']['file_limit'] == 1
    assert limited['coverage']['retained_unverified_documents'] == 1
    assert limited['documents'] == 2 and limited['deleted'] == 0
    assert limited['results'] == []
    (scope / 'a.md').write_text('---\ninvalid frontmatter with лекция', encoding='utf-8')
    (scope / 'b.md').unlink()
    broken = _index(scenario, query='лекция')
    assert broken['coverage']['skip_reasons']['unclosed_frontmatter'] == 1
    assert broken['documents'] == 2 and broken['deleted'] == 0
    assert broken['coverage']['retained_unverified_documents'] == 2
    assert broken['results'] == []
    (scope / 'a.md').unlink()
    (scope / '.hidden').mkdir()
    (scope / '.hidden/hidden.md').write_text('Hidden content')
    complete = _index(scenario)
    assert not complete['coverage']['truncated']
    assert complete['coverage']['skip_reasons']['excluded'] == 1
    assert complete['deleted'] == 2 and complete['documents'] == 0


@pytest.mark.parametrize('limiter, reason', [
    ({'max_entries': 1}, 'entry_limit'),
    ({'max_file_bytes': 3}, 'byte_limit'),
    ({'max_total_bytes': 3}, 'byte_limit'),
])
def test_scan_limits(scenario, limiter, reason):
    _index(scenario)
    report = _index(scenario, query='лекции', **limiter)
    assert report['coverage']['truncated']
    assert reason in report['coverage']['skip_reasons']
    assert report['documents'] == 2 and report['deleted'] == 0
    assert report['results'] == []


def test_binding_rejects_different_scope_root_and_inode(scenario, tmp_path):
    vault, _, db, _ = scenario
    _index(scenario)
    before = db.read_bytes()
    (vault / 'other').mkdir()
    with pytest.raises(ValueError, match='different vault or scope'):
        run_index(vault, 'other', db)
    other = tmp_path / 'other-vault'
    (other / 'notes').mkdir(parents=True)
    with pytest.raises(ValueError, match='different vault or scope'):
        run_index(other, 'notes', db)
    vault.rename(tmp_path / 'old-vault')
    (vault / 'notes').mkdir(parents=True)
    with pytest.raises(ValueError, match='different vault or scope'):
        run_index(vault, 'notes', db)
    assert db.read_bytes() == before


def test_symlinks_hardlinks_and_unsafe_scope_are_never_followed(scenario, tmp_path):
    vault, scope, db, _ = scenario
    outside = tmp_path / 'outside.md'
    outside.write_text('ISOLATED HIDDEN SOURCE')
    (scope / 'a.md').unlink()
    (scope / 'a.md').symlink_to(outside)
    (scope / 'c.md').hardlink_to(outside)
    (scope / 'directory').symlink_to(tmp_path, target_is_directory=True)
    report = _index(scenario, query='ISOLATED')
    assert report['coverage']['truncated']
    assert report['coverage']['skip_reasons']['special_file'] == 2
    assert report['coverage']['skip_reasons']['hardlink'] == 1
    assert report['results'] == []
    assert report['documents'] == 1
    vault_link = tmp_path / 'vault-link'
    vault_link.symlink_to(vault, target_is_directory=True)
    for root, name in ((vault_link, 'notes'), (vault, 'notes/directory'), (vault, '../other'), (vault, '/notes')):
        with pytest.raises(ValueError):
            run_index(root, name, db)


def test_database_paths_and_sidecars_reject_links(scenario, tmp_path):
    vault, scope, db, _ = scenario
    target = tmp_path / 'unrelated'
    target.write_bytes(b'Not a database')
    symlink = tmp_path / 'symlink.sqlite'
    symlink.symlink_to(target)
    hardlink = tmp_path / 'hardlink.sqlite'
    hardlink.hardlink_to(target)
    state_link = tmp_path / 'state-link'
    state_link.symlink_to(tmp_path, target_is_directory=True)
    for path in (Path('relative.sqlite'), scope / 'inside.sqlite', symlink, hardlink, state_link / 'db.sqlite'):
        with pytest.raises(ValueError):
            run_index(vault, 'notes', path)
    assert not (scope / 'inside.sqlite').exists()
    assert not db.exists()
    for suffix in ('-journal', '-wal', '-shm'):
        sidecar = db.with_name(db.name + suffix)
        for create_link in (sidecar.symlink_to, sidecar.hardlink_to):
            create_link(target)
            with pytest.raises(ValueError):
                run_index(vault, 'notes', db)
            assert not db.exists()
            sidecar.unlink()
    assert target.read_bytes() == b'Not a database'


def test_foreign_database_and_unknown_version_are_rejected(scenario):
    _, _, db, _ = scenario
    with sqlite3.connect(db) as connection:
        connection.execute('CREATE TABLE other(data TEXT)')
        connection.execute('INSERT INTO other VALUES (\'keep\')')
    db.chmod(0o600)
    original = db.read_bytes()
    with pytest.raises(ValueError, match='different application'):
        _index(scenario)
    assert db.read_bytes() == original
    db.unlink()
    _index(scenario)
    with sqlite3.connect(db) as connection:
        connection.execute('PRAGMA user_version=999')
    with pytest.raises(ValueError, match='Unsupported index database'):
        _index(scenario)


def test_source_rechecked_before_returning_hit(scenario, monkeypatch):
    _, scope, _, _ = scenario
    _index(scenario)
    original_search = local_index._search

    def mutate(*args, **kwargs):
        (scope / 'a.md').write_text('Source changed')
        return original_search(*args, **kwargs)

    monkeypatch.setattr(local_index, '_search', mutate)
    report = _index(scenario, query='лекции')
    assert report['results'] == []
    assert report['search']['matched_fragments'] == report['search']['unverified_fragments'] > 0
    assert report['search']['truncated']
    monkeypatch.setattr(local_index, '_search', original_search)
    assert _index(scenario, query='changed')['updated'] == 1


@pytest.mark.parametrize('field,value', [
    ('quote', 'Соседний абзац.'),
    ('before', 'Соседний абзац.'),
    ('after', ''),
    ('premise', 'Выдуманное условие'),
    ('verified_on', '2027-01-01'),
    ('links', '["Поддельная ссылка"]'),
])
def test_db_quote_context_and_metadata_are_verified(scenario, field, value):
    _, _, db, _ = scenario
    _index(scenario)
    with sqlite3.connect(db) as connection:
        connection.execute(f"UPDATE fragments SET {field}=? WHERE path='notes/a.md' AND paragraph=2", (value,))
    report = _index(scenario, query='лекции')
    assert report['search']['unverified_fragments'] == 1
    assert all(hit['paragraph'] != 2 for hit in report['results'])


@pytest.mark.parametrize('setting, metric, reason', [
    ('_MAX_FRAGMENTS', 'fragments', 'fragment limit'),
    ('_MAX_WORD_ROWS', 'words', 'word limit'),
])
def test_index_size_limit_rolls_back(scenario, monkeypatch, setting, metric, reason):
    _, scope, db, _ = scenario
    before = _index(scenario)
    original = db.read_bytes()
    (scope / 'c.md').write_text('Новый уникальный абзац.\n\nЕщё несколько разных слов.', encoding='utf-8')
    monkeypatch.setattr(local_index, setting, before[metric] + 1)
    with pytest.raises(ValueError, match=reason):
        _index(scenario)
    assert db.read_bytes() == original
    with sqlite3.connect(db) as connection:
        assert connection.execute('SELECT COUNT(*) FROM documents').fetchone()[0] == 2


def test_whitespace_fragment_is_skipped(scenario):
    _, scope, _, _ = scenario
    (scope / 'a.md').write_text('Начало' + ' ' * 3000 + 'Конец', encoding='utf-8')
    report = _index(scenario, query='конец')
    assert report['documents'] == 2
    assert report['fragments'] == 4
    assert any(hit['quote'].strip() == 'Конец' for hit in report['results'])


def test_preexisting_public_state_is_not_written(scenario):
    _, _, db, _ = scenario
    db.touch(mode=0o644)
    db.chmod(0o644)
    with pytest.raises(ValueError, match='accessible'):
        _index(scenario)
    assert db.read_bytes() == b''
    assert db.stat().st_mode & 0o777 == 0o644


def test_transaction_locks_before_scan_and_rolls_back_partial_update(scenario, monkeypatch):
    _, scope, db, _ = scenario
    _index(scenario)
    original = db.read_bytes()
    (scope / 'a.md').write_text('Изменение A', encoding='utf-8')
    (scope / 'b.md').write_text('Изменение B', encoding='utf-8')
    walk = local_index._IndexScan.walk
    extract = local_index.fragments
    checked = []

    def check_lock(self, descriptor, parts):
        with sqlite3.connect(db, timeout=0) as other:
            with pytest.raises(sqlite3.OperationalError, match='locked'):
                other.execute('BEGIN IMMEDIATE')
        checked.append(True)
        return walk(self, descriptor, parts)

    def fail_second(content):
        if content.endswith(' B'):
            raise ValueError('synthetic extraction failure')
        return extract(content)

    monkeypatch.setattr(local_index._IndexScan, 'walk', check_lock)
    monkeypatch.setattr(local_index, 'fragments', fail_second)
    with pytest.raises(ValueError, match='synthetic extraction failure'):
        _index(scenario)
    assert checked
    assert db.read_bytes() == original
    monkeypatch.setattr(local_index, 'fragments', extract)
    assert _index(scenario)['updated'] == 2


@pytest.mark.parametrize('name', ['', '   ', '.', '..', 'a/b', 'a\\b'])
def test_vault_name_validation(scenario, name):
    with pytest.raises(ValueError, match='Vault name'):
        _index(scenario, vault_name=name)


def test_cli_argument_errors(scenario, capsys):
    vault, _, db, _ = scenario
    assert main([str(vault), '--scope', 'notes', '--db', str(db), '--limit', '0']) == 2
    assert not capsys.readouterr().out
    assert not db.exists()
    args = [str(vault), '--scope', 'notes', '--db', str(db)]
    for duplicate in (['--scope', 'other'], ['--db', str(db.with_name('other.sqlite'))]):
        assert main(args + duplicate) == 2
        assert not capsys.readouterr().out
    assert not db.exists()
