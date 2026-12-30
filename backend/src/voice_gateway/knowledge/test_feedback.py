from datetime import date
import json
from unittest.mock import Mock

import pytest

from . import cross_topics as cross, feedback, synthesis
from .maintenance import maintain, _load
from .test_cross_topics import sample, item


def test_binding_and_privacy(tmp_path):
    store, _, spans = sample(tmp_path)
    _, data, paths = cross.inputs(_load(store), spans)
    code = feedback.code(data, paths, 1, 2)
    assert code == feedback.code(data, paths, 2, 1)
    raw = f'- {code} полезно\nтайный комментарий\n- {code} ошибка'
    assert feedback.votes(raw, data, paths) == [dict(left=1, right=2, rating='ошибка')]
    data['sources'][0]['quote'] += ' правка'
    assert not feedback.votes(raw, data, paths)


@pytest.mark.parametrize('rating', ['полезно', 'очевидно', 'ошибка', 'проверить'])
def test_synthesis_and_page(tmp_path, rating):
    store, texts, spans = sample(tmp_path)
    client = Mock(state=tmp_path, stop=None)
    client.call.return_value = dict(links=[item(1, 2)])
    output = tmp_path / 'briefs.json'
    def update(raw=''):
        synthesis.run(client, tmp_path, texts, [], spans, feedback_text=raw)
        reports = json.loads(output.read_text())
        maintain(store, date.today(), pairs=[], spans=spans, reports=reports)
        return store._read('Обзор/Между темами.md').decode()
    update()
    original = store._read(feedback.PATH).decode()
    raw = original.replace(' без-оценки\n', ' '+rating+'\n')+'\nНЕ ОТПРАВЛЯТЬ'
    store._write(feedback.PATH, raw.encode())
    client.call.return_value = dict(links=[item(2, 1)])
    page = update(raw)
    update(raw+' ещё комментарий')
    assert client.call.call_count == 4
    assert rating in str(client.call.call_args_list[-1].args[3]['feedback'])
    assert 'НЕ ОТПРАВЛЯТЬ' not in str(client.call.call_args_list)
    assert ('Сравнить' in page) == (rating in ('полезно', 'проверить'))
    assert store._read(feedback.PATH).decode() == raw
    update('')
    assert 'feedback' not in client.call.call_args_list[-1].args[3]


@pytest.mark.parametrize('reject_first', [True, False, None])
def test_change_rejection_to_pin_after_renumbering(tmp_path, reject_first):
    store, texts, spans = sample(tmp_path)
    notes = _load(store)
    client = Mock(state=tmp_path, stop=None)
    client.call.return_value = dict(links=[item(1, 2)])
    synthesis.run(client, tmp_path, texts, [], spans)
    _, data, paths = cross.inputs(notes, spans)
    code = feedback.code(data, paths, 1, 2)
    client.call.return_value = dict(links=[])
    if reject_first:
        synthesis.run(client, tmp_path, texts, [], spans, feedback_text=f'- {code} ошибка')
    from .store import digest
    raw = '---\ncategory: wiki/concepts/lamp\n---\nНовая выдержка из лампы.'
    store._write('ideas/00.md', raw.encode())
    texts['Затея/ideas/00.md'] = raw
    spans[digest(raw.encode())] = [(raw.index('Новая'), 25, -1, 0)]
    if reject_first is None:
        synthesis.run(client, tmp_path, texts, [], spans)
    synthesis.run(client, tmp_path, texts, [], spans, feedback_text=f'- {code} проверить')
    reports = json.loads((tmp_path / 'briefs.json').read_text())
    lines = '\n'.join(cross.render(_load(store), spans, reports))
    assert 'Сравнить' in lines and 'проверить' in lines and 'Новая выдержка' not in lines


def test_unreadable_feedback_is_not_a_reset(tmp_path):
    vault = tmp_path / 'vault'
    path = vault / 'Затея' / feedback.PATH
    path.parent.mkdir(parents=True)
    assert feedback.read(vault) == ''
    path.write_text('заметка')
    assert feedback.read(vault) == 'заметка'
    path.unlink()
    path.symlink_to(__file__)
    assert feedback.read(vault) is None
