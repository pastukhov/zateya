from ..dialog_search import dialog_search
from .grounding import ground


def test_home_scope_after_trip(tmp_path):
    for name, body in [('food', 'Домашний рецепт'), ('camera', 'Для проекта сервер на ноутбуке'),
                       ('trip', 'Маршрут через порт')]:
        (tmp_path / (name+'.md')).write_text('# Идея\n'+body)
    q = 'Расскажи про наш домашний сервер'
    result = dialog_search(tmp_path, q, {'question':'Про остров', 'paths':['trip.md']},
                           semantic=lambda *_: {'food.md':(.52,0), 'camera.md':(.55,0)})
    ground(result, q, None)
    assert not result['retrieved_pages']
    assert result['search']['gap'] == 'partial'
    assert 'pgvector' in str(result['repository'])
    assert 'Docker Compose' in str(result['repository'])


def test_missing_and_new_topic(tmp_path):
    for q in ['Что известно о маяке?', 'Какой процессор на сервере аренды?', 'Покажи маршрут на январь']:
        result = dialog_search(tmp_path, q)
        ground(result, q, None)
        assert result['search']['gap'] == 'missing'
        assert 'repository' not in result


def test_real_note_and_followup(tmp_path):
    (tmp_path/'host.md').write_text('# Домашний сервер\nУстановлено 32 ГБ памяти.')
    q = 'Что работает на домашнем сервере?'
    result = dialog_search(tmp_path, q)
    ground(result, q, None)
    assert result['retrieved_pages']
    assert result['repository']
    follow = dialog_search(tmp_path, 'А какие там контейнеры?', {'question':q,'paths':['host.md']})
    ground(follow, 'А какие там контейнеры?', q)
    assert follow['repository']


def test_action_alone_cannot_replace_the_target(tmp_path):
    (tmp_path/'camera.md').write_text('# Идея\nСервер работает на ноутбуке.')
    (tmp_path/'trip.md').write_text('# Путешествие\nУ нас удобные сервисы.')
    for q in ['Что работает на домашнем сервере?', 'Какие сервисы у нас на сервере?']:
        assert not dialog_search(tmp_path, q)['retrieved_pages']


def test_unrelated_project_question(tmp_path):
    result = dialog_search(tmp_path, 'Как работает Затея с гипотезами?')
    ground(result, 'Как работает Затея с гипотезами?', None)
    assert 'repository' not in result


def test_private_inventory_preserves_user_changes(tmp_path):
    from datetime import date
    from .maintenance import maintain
    from .store import KnowledgeStore
    store = KnowledgeStore(tmp_path, tmp_path / 'state')
    path = 'Обзор/Домашний сервер.md'
    maintain(store, date.today())
    card = store._read(path).decode()
    assert 'private: true' in card and 'publish: false' in card
    assert 'pgvector' in card and 'deploy/compose.production.yml' in card
    store._write(path, b'author')
    maintain(store, date.today())
    assert store._read(path) == b'author'


def test_incomplete_scan_and_vocative():
    result = {'retrieved_pages': [], 'search': {'truncated': True}}
    ground(result, 'Затея, какие сервисы используются в путешествии?', None)
    assert 'repository' not in result
    assert result['search']['gap'] == 'incomplete_scan'
