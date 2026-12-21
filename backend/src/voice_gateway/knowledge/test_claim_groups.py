from .claim_groups import groups


def record(path, entity, topic, claim=''):
    return dict(path=path, entity=entity, topic=topic, claim=claim, quote=claim)


def test_normalized_labels_and_content():
    rows = [
        record('a', 'Астра', 'бюджет', 'Выделили 8 рублей'),
        record('b', 'АСТРА', 'финансы', 'Выделили 12 рублей'),
        record('c', 'Лилия', 'бюджета', 'Другие сведения'),
        record('d', 'Поставки', 'Сроки', 'Гарантия оборудования 12 месяцев'),
        record('e', 'Контракт', 'Условия', 'Гарантия оборудования 24 месяца'),
        record('f', 'Погода', 'Осадки', 'Ожидается дождь'),
    ]
    actual = groups(rows)
    assert any({0, 1} <= set(group) for group in actual)
    assert any({0, 2} <= set(group) for group in actual)
    assert any({3, 4} <= set(group) for group in actual)
    assert all(5 not in group for group in actual)
    assert groups(rows + [record('g', 'Unknown', 'isolated')]) == actual


def test_single_document_is_excluded():
    assert groups([record('a', 'Астра', 'бюджет')] * 100) == []


def test_large_groups_are_bounded_and_cover_every_claim():
    rows = [record(str(index), 'Астра', 'бюджет') for index in range(10000)]
    actual = groups(rows)
    assert len(actual) < 500
    assert all(2 <= len(group) <= 32 for group in actual)
    assert set().union(*map(set, actual)) == set(range(10000))
    assert len({tuple(group) for group in actual}) == len(actual)


def test_unbalanced_documents_preserve_claim_coverage():
    rows = [record('a', 'Астра', 'бюджет', str(index)) for index in range(100)]
    rows.append(record('b', 'Астра', 'бюджет'))
    actual = groups(rows)
    assert set().union(*map(set, actual)) == set(range(101))
    assert all(100 in group and len(group) <= 32 for group in actual)
