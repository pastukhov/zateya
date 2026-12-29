"""Offline acceptance checks, using invented material only."""
from datetime import date

import pytest

from ..dialog_search import dialog_search
from .maintenance import parse_note
from .store import digest


@pytest.mark.parametrize('query,expected', [
    ('Какая ночь в начале поездки ещё не подтверждена?', ['4–5']),
    ('Когда обратный вылет из Лимы и прилёт в Осло?', ['17:20', '09:15']),
    ('Какой причал указан для прибытия на остров Синий?', ['Blue Pier']),
    ('Какая бронь есть на 2048 год?', []),
])
def test_evidence_search(tmp_path, query, expected):
    (tmp_path/'confirmed.md').write_text('# Перелёты\nЛима | 14.02.2031 | 17:20\nОсло | 15.02.2031 | 09:15')
    (tmp_path/'overview.md').write_text('# План\n## Основной маршрут\nНочь 4–5 февраля пока не подтверждена.')
    (tmp_path/'book.md').write_text('# Логистика\nОстров Синий. Прибытие на Blue Pier.')
    (tmp_path/'old.md').write_text('---\nstatus: draft\n---\n# Бронь и причал на остров Синий\nЛима и Осло')
    (tmp_path/'private.md').write_text('---\nai_review: false\n---\n# Бронь 2048\nprivate')
    pages = dialog_search(tmp_path, query)['retrieved_pages']
    if not expected:
        assert not pages
        return
    assert any(all(word in ' '.join(x['quote'] for x in p['quotes']) for word in expected)
               for p in pages[:3])


def test_test_recording_is_not_a_recommendation():
    from .trails import revisit
    notes = {'ideas/a.md': parse_note('a', b'---\ncreated: 2025-01-01\n---\nOld idea'),
             'ideas/b.md': parse_note('b', '---\ntitle: Тестовая запись\ncreated: 2026-03-05\n---\nПроба'.encode())}
    a, b = notes
    pairs = [(a, digest(notes[a]['raw']), b, digest(notes[b]['raw']), .9)]
    assert 'Свежая перекличка' not in str(revisit(notes, {a:a,b:b}, pairs, date(2026,3,7), []))


def test_calendar_and_gap_boundaries():
    from .quality import gap_key, period_supported
    assert not period_supported('В начале года обсуждали новый экран', ['2026-09', '2026-10'])
    assert period_supported('Осенью обсуждали новый экран', ['2026-09', '2026-10'])
    assert gap_key('Где ночёвка 3–4 марта?') == gap_key('Не подтверждена ночь с 3 на 4 марта')
    assert gap_key('Где ночёвка 3–4 марта?') != gap_key('Где ночёвка 4–5 марта?')


def test_draft_cannot_confirm_a_fact():
    from .quality import check_statement
    source = {'status':'draft','excerpts':['Рейс на остров 4 марта.']}
    assert not check_statement('Рейс 4 марта подтверждён.', 'confirmed', [source])
    assert not check_statement('Рейс 7 марта.', 'option', [source])
    assert check_statement('Вариант рейса 4 марта.', 'option', [source])


def test_primary_heading_does_not_confirm_unrelated_draft():
    from .quality import check_statement
    sources = [dict(status='primary', excerpts=['Подтверждена гостиница на озере 8 мая.']),
               dict(status='draft', excerpts=['Катер на остров 8 мая.'])]
    assert not check_statement('Катер на остров 8 мая подтверждён.', 'confirmed', sources)
    assert not check_statement('Бронь подтверждена.', 'confirmed', [
        dict(status='primary', excerpts=['Бронь не подтверждена.'])])


def test_small_domain_keeps_a_card():
    from .quality import balanced
    notes = {str(i):dict(meta={'category': 'x' if i < 25 else 'y'}) for i in range(26)}
    ranking = balanced(list(notes), {p:[p] for p in notes}, notes)
    assert ranking[:2] == ['0','25']


def test_gap_keeps_all_sources():
    from .desk import merge_gaps
    result = '\n'.join(merge_gaps([('остров', 'Где ночёвка 3–4 марта?', ['a']),
                                   ('отпуск', 'Не подтверждена ночь с 3 на 4 марта', ['b'])]))
    assert result.count('## ') == 1 and 'a · b' in result


def test_measure_requires_same_document():
    from .quality_eval import measure
    pages = [dict(content='a', quotes=[dict(quote='x')]),
             dict(content='x', quotes=[dict(quote='y')])]
    assert measure(pages, ['x','y']) == dict(first=2, quoted=None, count=2)


def test_minor_category_gets_room_without_growing_unrelated_tags():
    from .topic_pages import discover
    notes = {}
    pairs = []
    for group, count in [('Атлас', 4), ('Схемы', 2)]:
        for i in range(count):
            p = f'ideas/{group}{i}.md'
            raw = f'---\ncategory: {group}\ntags: [{group}]\n---\n{group} {i}'.encode()
            notes[p] = parse_note(p, raw)
            if i:
                a = f'ideas/{group}0.md'
                pairs.append([a, digest(notes[a]['raw']), p, digest(raw), .88])
    assert 'схемы' in discover(notes, pairs, {})


def test_primary_heading_scope():
    from .synthesis import quote_rows
    from .quality import supported
    rows = quote_rows(dict(sources=[dict(status='primary', id=1, excerpts=[
        '## Подтверждённые перелёты\nЛима — Осло 4 марта, 17:20.\n## Основной план\nЛима — Осло 4 марта, 17:20.'])]))
    claim = dict(kind='confirmed', text='Лима — Осло 4 марта, 17:20 подтверждён.')
    assert supported(dict(claim, refs=[1]), rows)['proof'][0].startswith('Подтверждённые')
    assert not supported(dict(claim, refs=[2]), rows)['text']


def test_overnight_scope():
    from .quality import gap_key
    assert len({gap_key(f'Где ночёвка 3–4 марта {year} в {city}?')
                for year in (2030, 2031) for city in ('Лиме', 'Осло')}) == 4


def test_card_shortlist_is_bounded(monkeypatch):
    from . import quality, desk
    seen = []
    monkeypatch.setattr(quality, 'balanced', lambda items, *_: seen.extend(items) or items)
    text = ' '.join(f'API{i}' for i in range(500))
    note = dict(meta={}, title='Сервисы', plain_raw=text, preview=text, raw=text.encode())
    lines = desk.cards({'p': note}, {}, {'p': 'source'})
    assert len(seen) == 96
    assert sum(line.startswith('## ') for line in lines) == 24


@pytest.mark.parametrize('claim', ['Гостиница забронирована.', 'Рейс оплачен.', 'План утверждён.'])
def test_negated_confirmation(claim):
    from .quality import check_statement
    for negation in (' не ', ' не была '):
        source = dict(status='primary', excerpts=[claim.replace(' ', negation)])
        assert not check_statement(claim, 'confirmed', [source])


@pytest.mark.parametrize('boundary', ['до 2031 года', 'после 2029 года', 'с 2028 года'])
def test_boundary_does_not_require_literal_year(tmp_path, boundary):
    (tmp_path/'project.md').write_text('# Орион\nВ 2030 году решили использовать плату Орион версии Б.')
    assert dialog_search(tmp_path, f'Что решили по проекту Орион {boundary}?')['retrieved_pages']


def test_unresolved_confirmation_question():
    from .quality import check_statement
    source = dict(status='primary', excerpts=['Гостиница на озере 4 марта пока не подтверждена.'])
    assert check_statement('Подтверждена ли гостиница на озере 4 марта?', 'question', [source])
    assert not check_statement('Подтверждена гостиница на озере 4 марта.', 'question', [source])


def test_date_equivalence():
    from .quality import check_statement
    source = dict(status='confirmed', excerpts=['Лима — Осло, 04.03.2031, 17:20.'])
    assert check_statement('Лима — Осло 4 марта 2031, 17:20.', 'confirmed', [source])
    assert not check_statement('Лима — Осло 4 мая 2031, 17:20.', 'confirmed', [source])


def test_two_confirmed_legs():
    from .quality import check_statement
    source = [dict(status='confirmed', excerpts=[line]) for line in
              ('Обратный вылет из Лимы 14 марта, 17:20.', 'Прилёт в Осло 15 марта, 09:15.')]
    claim = 'Вылет из Лимы 14 марта, 17:20. Прилёт в Осло 15 марта, 09:15.'
    assert check_statement(claim, 'confirmed', source)
    source[1]['status'] = 'active'
    assert not check_statement(claim, 'confirmed', source)


def test_explicit_concept_confirmation():
    from .quality import check_statement
    claim = 'Утверждена версия Б.'
    assert check_statement(claim, 'summary', [dict(status='concept', excerpts=[claim])])
    assert not check_statement(claim, 'summary', [dict(status='concept', excerpts=['Возможна версия Б.'])])


def test_subject_before_timetable(tmp_path):
    (tmp_path/'lima.md').write_text('# Лима\nОбратный вылет из Лимы 14 марта.')
    for i in range(5):
        (tmp_path/f'other{i}.md').write_text(f'# Перелёты {i}\nОбратный вылет из Осло 15 марта, 17:20.')
    pages = dialog_search(tmp_path, 'Когда обратный вылет из Лимы?')['retrieved_pages']
    assert 'Лимы' in pages[0]['content']


def test_author_choice_is_not_a_booking():
    from .quality import check_statement
    claim = 'Решили использовать плату Орион версии Б.'
    source = dict(status='primary', heading='Основной вариант', excerpts=[claim])
    assert check_statement(claim, 'decision', [source])
    assert not check_statement('Плата Орион оплачена.', 'confirmed', [source])
    assert not check_statement(claim, 'decision', [dict(source, excerpts=['Не решили использовать плату Орион.'])])


def test_url_is_not_a_year(tmp_path):
    query = 'Какая бронь есть на 2048 год?'
    path = tmp_path/'hotel.md'
    path.write_text('# Бронь\nБронь [отеля](https://example.org/Road%2048) без даты.')
    assert not dialog_search(tmp_path, query)['retrieved_pages']
    path.write_text('# Бронь\nБронь [отеля на 2048 год](https://example.org/Road%2048).')
    assert dialog_search(tmp_path, query)['retrieved_pages']


def test_partial_answer_preserves_kind_and_citation():
    from .desk import answer_text
    empty = dict(text='', refs=[])
    report = dict(answer=empty, summary=empty, state=empty, details=dict(
        text='Есть вариант.', proof=['Вариант А'], kind='option', refs=[1]))
    result = answer_text(report, ['source'])
    assert 'Вариант А' in result and '**Вариант**' in result and 'source' in result
    assert 'Недостаточно данных' in answer_text(dict(report, details=empty), ['source'])


def test_overnight_paraphrase_keeps_itinerary():
    from .quality import gap_key
    base = gap_key('Что ставить на ночь 3–4 марта в основном маршруте?')
    assert base == gap_key('Что запланировано на ночи 3–4 марта в основном маршруте?')
    assert base != gap_key('Что запланировано на ночи 3–4 марта в запасном маршруте?')
