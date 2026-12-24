from datetime import date
import pytest

from .maintenance import due, maintain, TOPIC
from .review_page import PAGE, publish_page
from .store import KnowledgeStore, KnowledgeConflict


@pytest.fixture
def store(tmp_path):
    vault = tmp_path / 'vault'
    vault.mkdir()
    return KnowledgeStore(vault, tmp_path / 'state')


def test_deadlines():
    assert due({'review_after':'2026-03-01','verified':'2000-12-01'}) == date(2026,3,1)
    assert due({'verified':date(2026,1,1),'updated':'1999-02-01'}) == date(2026,6,30)
    assert due({'updated':'2026-01-01T04:05:00Z'}) == date(2026,6,30)
    assert due({'verified':'invalid'}) is None
    assert due({}) is None


def test_cycle_keeps_author_text_and_review(store):
    path = 'wiki/concepts/tea.md'
    original = '---\ntitle: Чай\n---\n# Чай\n\nМои правки.'
    store._write(path, original.encode())
    store._write(PAGE, 'Моё вступление'.encode())
    body = 'Купить зелёный чай в магазине около дома.'
    for name, metadata in [('one', 'category: wiki/concepts/tea\nreview_after: 2026-06-30'),
                           ('two', 'topics: ["[[Затея/wiki/concepts/tea]]"]\nprivate: true'),
                           ('three', 'ai_review: false\ncategory: wiki/concepts/tea')]:
        store._write('ideas/'+name+'.md', f'---\n{metadata}\n---\n# Мысль\n{body}'.encode())
    today = date(2026,6,30)
    assert maintain(store, today)['topics'] == 1
    text = store._read(path).decode()
    assert text.startswith(original) and TOPIC in text
    assert 'one.md' in text and 'two.md' in text and 'three.md' not in text
    report = store._read(PAGE).decode()
    assert report.startswith('Моё вступление') and '2026-06-30' in report
    assert 'one.md' in report and 'two.md' in report and 'three.md' not in report
    assert 'Совпадающие' in report
    assert not maintain(store, today)['written']
    publish_page(store, [dict(id="q", status="open", question="Проверить?", citations=[])])
    assert 'Совпадающие' in store._read(PAGE).decode()
    store._write(path, text.replace('one.md','ручная правка').encode())
    with pytest.raises(KnowledgeConflict):
        maintain(store, today)
    assert 'ручная правка' in store._read(path).decode()


def test_no_topic_from_ambiguous_titles_and_no_fabricated_link(store):
    for topic in ['one','two']:
        store._write(f'wiki/concepts/{topic}.md', b'---\ntitle: same\n---\nbody')
    store._write('ideas/a.md', b'---\ncategory: same\n---\ntext')
    assert not maintain(store, date.today())['topics']


def test_managed_content_is_not_an_author_edit():
    from .revisions import digest
    from .maintenance import topic_block
    assert digest('a.md','My own words') == digest('a.md','My own words\n\n'+topic_block(['link']))


def test_nightly_catchup_and_possible_links(store):
    from datetime import datetime
    from .maintenance import scheduled, LOCAL
    phrase = 'Проверить давление горячей воды перед установкой нового фильтра'
    store._write('ideas/a.md', phrase.encode())
    store._write('ideas/b.md', (phrase+' дома').encode())
    store._write('wiki/concepts/water.md', phrase.encode())
    morning = datetime(2026, 6, 30, 3, tzinfo=LOCAL)
    assert scheduled(store, morning.replace(hour=2))['written']
    report = store._read(PAGE).decode()
    assert 'Возможно, одна идея' in report and 'Возможные связи' in report
    assert '2026-06-29' in report
    assert scheduled(store, morning)['written']
    assert '2026-06-30' in store._read(PAGE).decode()
    assert not scheduled(store, morning)['written']


def test_generated_previews_are_not_search_evidence(store):
    from .maintenance import topic_block
    from .retrieval import VaultRetrieval
    from .store import digest
    raw = ('Author\n\n'+topic_block(['Generated'])+'\n').encode()
    store._write('wiki/concepts/a.md', raw)
    record, = VaultRetrieval(store.root, respect_ai_review=True).scan().values()
    assert record[-2] == 'Author'
    assert record[-1] == digest(raw)


@pytest.mark.parametrize('marker', [TOPIC, '<!-- zateya:night:start -->'])
def test_middle_block_preserves_paragraphs(store, marker):
    from .maintenance import ENDS
    from .retrieval import VaultRetrieval
    raw = f'First\n\n{marker}\nGenerated\n{ENDS[marker]}\nSecond'.encode()
    store._write('ideas/a.md', raw)
    record, = VaultRetrieval(store.root, respect_ai_review=True).scan().values()
    assert record[-2] == 'First\n\nSecond'
