import pytest

from .review_rules import classify


def assess(classification, a, b, quote_a='Первое утверждение', quote_b='Второе утверждение'):
    citations = [{'path': a, 'quote': quote_a}, {'path': b, 'quote': quote_b}]
    return classify({'classification': classification, 'citations': citations},
                    {a: quote_a, b: quote_b})[0]


@pytest.mark.parametrize('classification, status', [
    ('conflict', 'open'), ('uncertain', 'open'), ('context', 'false_positive'),
    ('consistent', 'false_positive'), ('changed', 'obsolete'),
])
def test_model_classification(classification, status):
    assert assess(classification, 'a.md', 'b.md') == status


def test_metadata_on_separate_destination_guides():
    a = 'Вьетнам и Камбоджа — А (путеводитель 2027).md'
    b = 'Вьетнам и Камбоджа — Б (путеводитель 2027).md'
    assert assess('conflict', a, b, '> status: проверено', '> checked_at: 2026-12-01') == 'false_positive'
    assert assess('conflict', a, b, 'Первичные проверки: гостиницы', 'Первичные проверки: паромы') == 'false_positive'
    assert assess('conflict', a, a, '> status: проверено', '> status: неизвестно') == 'open'


def test_itinerary_alternatives_and_factual_claims():
    a = 'Вьетнам — маршрут через Ong Lang (январь 2027).md'
    b = 'Вьетнам — маршрут через Vung Bau (январь 2027).md'
    assert assess('conflict', a, b, 'Переезд утром', 'Переезд вечером') == 'alternative'
    assert assess('conflict', a, b, 'Виза нужна', 'Виза не нужна') == 'open'
    assert assess('conflict', a, 'другой маршрут.md', 'Переезд утром', 'Переезд вечером') == 'open'


def test_periods_require_manual_review_if_model_reported_conflict():
    assert assess('conflict', 'a.md', 'b.md', 'По состоянию на ноябрь — 10', 'По состоянию на декабрь — 20') == 'open'


def test_distinct_snapshot_dates_and_shared_dates():
    a = 'По состоянию на 2026-11-01 сумма 10'
    b = 'По состоянию на 2026-12-01 сумма 20'
    assert assess('conflict', 'a.md', 'b.md', a, b) == 'false_positive'
    assert assess('conflict', 'a.md', 'b.md', a, b.replace('-12-', '-11-')) == 'open'


def test_variants_need_context_in_both_notes():
    item = dict(classification='conflict', citations=[
        dict(path='a.md', quote='**Ночь:** город'), dict(path='b.md', quote='**Ночь:** остров')])
    texts = {'a.md': 'Варианты маршрутов', 'b.md': 'Подтверждённое бронирование'}
    assert classify(item, texts)[0] == 'open'
    texts['b.md'] = 'Предварительные программы'
    assert classify(item, texts)[0] == 'alternative'
