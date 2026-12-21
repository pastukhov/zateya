from .priority import signals


def test_comparable_amounts():
    assert signals(
        'Стоимость ремонта по счёту Г-33 — 2000 рублей.',
        'Стоимость ремонта по счёту Г-33 — 3000 рублей.',
    ) == ['different_amount']


def test_explicit_revision():
    assert signals(
        'Стоимость ремонта по счёту Г-33 — 2000 рублей.',
        'Стоимость ремонта по счёту Г-33 пересмотрели: 3000 рублей.',
    ) == []


def test_different_group():
    assert signals(
        'Начало встречи взрослой группы 20 марта 2026 в 10:00.',
        'Начало встречи детской группы 20 марта 2026 в 12:00.',
    ) == []


def test_opposing_permission():
    assert signals(
        'Публикация фотографий разрешена. Разрешено размещать фотографии участников.',
        'Запрещено размещать фотографии участников.',
    ) == ['opposite_policy']


def test_duplicate():
    quote = 'Опубликованы фотографии участников с их согласия.'
    assert signals(quote, quote) == []


def test_equivalent_times():
    assert signals(
        'Начало технического семинара 11 марта 2026 в 8:00.',
        'Начало технического семинара 11 марта 2026 в 08:00.',
    ) == []


def test_distinct_currencies():
    assert signals(
        'Стоимость ремонта по счёту Г-33 — 2000 рублей.',
        'Стоимость ремонта по счёту Г-33 — 3000 евро.',
    ) == []


def test_location_counterexample():
    assert signals(
        'Каждая проверенная машина находилась в помещении ремонтной станции.',
        'Проверенная машина ремонтной станции находилась на улице.',
    ) == ['possible_counterexample']


def test_age_threshold():
    assert signals(
        'Всем зачисленным участникам секции в 2026 году 21 год.',
        'Зачисленный участник секции родился в 2008 году.',
    ) == ['possible_age_counterexample']


def test_negated_permission():
    assert signals(
        'Экспорт клиентских данных не разрешено выполнять.',
        'Экспорт клиентских данных запрещено выполнять.',
    ) == []
