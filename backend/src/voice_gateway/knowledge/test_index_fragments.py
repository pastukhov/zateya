import pytest

from .index_fragments import fragments


def test_crlf_paragraphs_preserve_literal_quotes_and_context():
    first = '# Журнал'
    second = (
        '  Замеры   температуры готовы.  \r\n'
        'Условие: окно  закрыто\r\n'
        'Проверено: 2024-02-29'
    )
    third = 'Следующий абзац.'
    content = '\r\n' + first + '\r\n   \r\n' + second + '\r\n\r\n' + third + '\r\n'
    result = list(fragments(content))
    assert [item['paragraph'] for item in result] == [1, 2, 3]
    assert [item['quote'] for item in result] == [first, second, third]
    for item in result:
        start = content.index(item['quote'])
        end = start + len(item['quote'])
        assert item['before'] == content[:start]
        assert item['after'] == content[end:]
    assert result[1]['premise'] == 'окно  закрыто'
    assert result[1]['verified_on'] == '2024-02-29'
    assert result[0]['premise'] is None
    assert result[2]['verified_on'] is None


def test_long_paragraph_keeps_all_characters_and_one_number():
    first = 'я' * 1199 + '\r\n' + 'э' * 1201 + '\r\nПроверено: 2026-12-01'
    content = first + '\r\n\r\nУсловие: сухой грунт.'
    chunks = list(fragments(content))
    assert [item['paragraph'] for item in chunks] == [1, 1, 1, 2]
    assert ''.join(item['quote'] for item in chunks[:-1]) == first
    assert all(len(item['quote']) <= 1200 for item in chunks)
    assert not chunks[0]['quote'].endswith('\r')
    assert all(item['verified_on'] == '2026-12-01' for item in chunks[:-1])
    offset = 0
    for item in chunks[:-1]:
        assert item['before'] == content[max(0, offset - 350):offset]
        offset += len(item['quote'])
        assert item['after'] == content[offset:offset + 350]
    assert chunks[-1]['premise'] == 'сухой грунт.'
    assert chunks[-1]['verified_on'] is None
    assert max(len(item['before']) for item in chunks) == 350
    assert max(len(item['after']) for item in chunks) == 350


@pytest.mark.parametrize('content', [
    '', ' \r\n\t\r\n', '\n\n',
])
def test_whitespace_is_not_a_fragment(content):
    assert list(fragments(content)) == []


@pytest.mark.parametrize('content', [
    '2026-05-01', 'Дата: 2026-05-01', 'Встреча запланирована на 2026-05-01',
    'Проверено: 2026-02-29', 'Проверено: 2026-04-31', 'Проверено: 0000-01-01',
    'Проверено: 2026-13-01', 'Проверено: 2026-1-01', 'Проверено: 2026-12-01n',
    'Проверено: 2026-12-01-08', 'Проверено: 2026-12-01\nПроверено: 2026-12-02',
])
def test_no_inferred_or_impossible_verification_dates(content):
    result, = fragments(content)
    assert result['verified_on'] is None


def test_explicit_metadata_supports_common_markdown_and_inline_labels():
    content = (
        '**Предпосылка:** исходный  образец есть\n'
        '- Условия: требуется вентиляция; Проверено: 2026-01-31.\n'
        'Verified on: 2026-01-31'
    )
    result, = fragments(content)
    assert result['premise'] == 'исходный  образец есть\nтребуется вентиляция;'
    assert result['verified_on'] == '2026-01-31'


def test_local_links_are_normalized_without_following_them():
    content = (
        '[[Папка/Замеры#Таблица|данные]] и [другой вид](Папка/Замеры). '
        '[Запись](Папка/Мои%20замеры.md#2026) '
        '[Справка](<Другие материалы/Описание.md> "заголовок") '
        '[[путь/лист 2]] [файл](источник.md "подпись") '
        '[внешняя](https://example.test/x) [[https://example.test/y]] '
        '[сеть](//server/path) [вверх](../private.md) '
        '[[/root/file]] [[folder/../../private]] [код](%2e%2e/private.md) '
        '[неверный](%ZZ.md) [диск](C:/Windows) [[#локальный якорь]] '
        '[почта](mailto:a@example.test) [абсолютный](/etc/passwd) '
        '[сломано](target "[неполное") [[без закрытия'
    )
    result, = fragments(content)
    assert result['links'] == [
        'Папка/Замеры', 'Папка/Мои замеры.md', 'Другие материалы/Описание.md',
        'путь/лист 2', 'источник.md',
    ]
    assert result['quote'] == content


def test_link_crossing_piece_boundary_is_preserved_once():
    content = 'я' * 1198 + ' [[Папка/Заметка|ссылка]] и [[Ещё]]'
    result = list(fragments(content))
    assert len(result) == 2
    assert ''.join(item['quote'] for item in result) == content
    assert result[0]['links'] == ['Папка/Заметка']
    assert result[1]['links'] == ['Ещё']


def test_lone_cr_separates_paragraphs_and_preserves_line_breaks():
    assert [item['quote'] for item in fragments('один\rвторой\r\rтретий')] == [
        'один\rвторой', 'третий',
    ]


def test_large_broken_markdown_is_preserved_but_not_linked():
    content = '[a](source' + ' ' * 50000 + '"не закрытая подпись)'
    result = list(fragments(content))
    assert ''.join(item['quote'] for item in result) == content
    assert not any(item['links'] for item in result)


@pytest.mark.parametrize('content', [
    'Условие: ' + 'а' * 5000,
    ('Условие: ' + 'а' * 800 + '\n') * 5 + 'Конец.',
])
def test_oversized_premises_remain_in_quotes_without_metadata_duplication(content):
    result = list(fragments(content))
    assert ''.join(item['quote'] for item in result) == content
    assert all(item['premise'] is None for item in result)
