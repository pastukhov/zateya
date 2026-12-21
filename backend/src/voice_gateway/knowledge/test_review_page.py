import json

import pytest

from .review_page import BEGIN, END, PAGE, publish_page
from .store import KnowledgeConflict, KnowledgeStore, digest


@pytest.fixture
def store(tmp_path):
    vault = tmp_path / 'vault'
    vault.mkdir()
    return KnowledgeStore(vault, tmp_path / 'state')


def row(**overrides):
    return dict(id='review1', question='Есть противоречие?', status='open',
                citations=[dict(path='Затея/ideas/Идея.md', quote='Старый текст.')],
                **overrides)


def test_empty_does_not_create_page(store):
    assert not publish_page(store, [])
    assert store._read(PAGE) is None
    store._write(PAGE, b'author\n')
    assert not publish_page(store, [])
    assert store._read(PAGE) == b'author\n'


def test_preserves_author_text_and_publishes_history(store):
    store._write(PAGE, 'до\n\nОткрытых вопросов нет.\n\nпосле\n'.encode())
    assert publish_page(store, [row()])
    page = store._read(PAGE).decode()
    assert page.startswith('до\n\n' + BEGIN)
    assert page.endswith(END + '\n\nпосле\n')
    assert '[Идея](../ideas/' in page
    assert 'Открытых вопросов нет.' not in page
    assert not publish_page(store, [row()])
    store._write(PAGE, ('авторская строка\n' + page).encode())
    resolved = {**row(), 'status': 'resolved', 'reason': 'Новая цена', 'decided_at': '2026-12-21T12:00:00Z'}
    assert publish_page(store, [resolved])
    page = store._read(PAGE).decode()
    assert page.startswith('авторская строка\nдо')
    assert 'История решений' in page
    assert 'Новая цена' in page
    assert '2026\\-12\\-21T12\\:00\\:00Z' in page
    tasks = sorted(
        (json.loads(item.read_text()) for item in (store.root / '.sync').glob('*.json')),
        key=lambda task: task['created_ns'],
    )
    assert len(tasks) == 2
    assert tasks[-1]['files'] == {'Затея/' + PAGE: digest(page.encode())}


def test_managed_edits_are_refused(store):
    publish_page(store, [row()])
    changed = store._read(PAGE).replace('противоречие'.encode(), 'заметка автора'.encode())
    store._write(PAGE, changed)
    with pytest.raises(KnowledgeConflict):
        publish_page(store, [])
    assert store._read(PAGE) == changed


def test_removing_managed_markers_is_refused(store):
    publish_page(store, [row()])
    store._write(PAGE, b'author changed the page')
    with pytest.raises(KnowledgeConflict):
        publish_page(store, [row()])
    assert store._read(PAGE) == b'author changed the page'


def test_replays_partial_write(store, monkeypatch):
    apply = store._apply

    def interrupt(changes):
        apply(changes[:1])
        raise OSError('interrupted')

    monkeypatch.setattr(store, '_apply', interrupt)
    with pytest.raises(OSError):
        publish_page(store, [row()])
    assert store._read(PAGE) is not None
    assert not list((store.root / '.sync').glob('*.json'))
    monkeypatch.setattr(store, '_apply', apply)
    assert not publish_page(store, [row()])
    assert len(list((store.root / '.sync').glob('*.json'))) == 1


def test_untrusted_markup_is_escaped(store):
    hostile = {**row(), 'question': BEGIN + '\n# heading',
               'citations': [dict(path='Затея/wiki/a](malicious).md', quote='![[image]] <html>')]}
    publish_page(store, [hostile])
    page = store._read(PAGE).decode()
    assert page.count(BEGIN) == 1
    assert 'a%5D%28malicious%29.md' in page
    assert '![[image]]' not in page
    assert '<html>' not in page
