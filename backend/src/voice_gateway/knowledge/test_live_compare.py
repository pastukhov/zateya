import hashlib

import pytest

from .live_compare import compare_new


NEW = 'Затея/ideas/Новая.md'
OLD = 'Затея/ideas/Старая.md'
TEXT = '# План проекта\n\nБюджет Астры 8 рублей.\n'
PREVIOUS = '# Решение проекта\n\nБюджет Астры 12 рублей.\n'


def prior(path=OLD, text=PREVIOUS, quote='Бюджет Астры 12 рублей.', **fields):
    return dict(dict(path=path, sha256=hashlib.sha256(text.encode()).hexdigest(),
                     link='link', quote=quote, entity='Астра', topic='бюджет',
                     claim='12 рублей'), **fields)


class Client:
    def __init__(self, classification='conflict'):
        self.calls = []
        self.classification = classification

    def call(self, stage, model, instructions, data, schema, validate):
        self.calls.append((stage, model, instructions, data))
        assert 'untrusted' in instructions
        if stage == 'extract':
            result = {'claims': [
                {'index': item['index'], 'entity': 'Астра', 'topic': 'бюджет', 'claim': '8 рублей'}
                for item in data['phrases'] if 'Бюджет' in item['text']
            ]}
        elif stage == 'live_compare':
            assert schema['properties']['pairs']['items']['properties']['left']['enum'] == [0]
            result = {'pairs': [{'left': 0, 'right': i} for i in range(1, len(data['claims']))]}
        else:
            assert stage == 'live_confirm'
            result = {'classification': self.classification, 'reason': 'Причина.'}
        validate(result)
        return result


def test_incremental_context():
    client = Client()
    records, decisions = compare_new(client, NEW, TEXT, [prior()], {NEW: TEXT, OLD: PREVIOUS})
    assert len(records) == len(decisions) == 1
    assert decisions[0]['citations'] == [records[0], prior()]
    assert client.calls[-1][3]['left']['heading'] == '# План проекта'
    assert client.calls[-1][3]['right']['quote'] == prior()['quote']
    assert 'Новая' not in str(client.calls)
    assert 'Старая' not in str(client.calls)
    assert 'Затея/ideas' not in str(client.calls)
    assert [call[0] for call in client.calls] == ['extract', 'live_compare', 'live_confirm']


@pytest.mark.parametrize('classification', ['context', 'changed', 'uncertain', 'consistent'])
def test_nonconflict_excluded(classification):
    _, decisions = compare_new(Client(classification), NEW, TEXT, [prior()], {NEW: TEXT, OLD: PREVIOUS})
    assert decisions == []


def test_exclude_stale_unrelated_missing_and_service():
    client = Client()
    paths = {NEW: TEXT, OLD: PREVIOUS, 'service.md': '> [!site-check]\n> Бюджет Астры 12 рублей.',
             'unrelated.md': 'Кошка спит.'}
    records = [
        prior(text=PREVIOUS + 'Изменено.'),
        prior(quote='Цитата отсутствует'),
        prior(path='missing.md'),
        prior(path=NEW, text=TEXT, quote='Бюджет Астры 8 рублей.'),
        prior(path='service.md', text=paths['service.md']),
        prior(path='unrelated.md', text=paths['unrelated.md'], quote='Кошка спит.',
              entity='Кошка', topic='сон', claim='Кошка заснула'),
    ]
    assert compare_new(client, NEW, TEXT, records, paths)[1] == []
    assert [call[0] for call in client.calls] == ['extract']


def test_sensitive_and_service_not_sent():
    client = Client()
    text = ('---\nsecret: PRIVATE_MARKER\n---\n'
            '> [!site-check]\n> Бюджет Астры 6 рублей.\n\n'
            'password: PRIVATE_MARKER\n<!-- PRIVATE_MARKER -->\n'
            '<!-- site-private:start -->\n\n> [!info]- Связи Затеи\n> Бюджет 7 рублей.\n<!-- site-private:end -->\n'
            '```\nPRIVATE_MARKER\n```\n' + TEXT)
    records, decisions = compare_new(client, NEW, text, [prior()], {NEW: text, OLD: PREVIOUS})
    assert len(records) == len(decisions) == 1
    assert 'PRIVATE_MARKER' not in str(client.calls)
    assert '6 рублей' not in str(client.calls)
    assert '7 рублей' not in str(client.calls)



def test_common_topic_without_content_or_entity_match_is_insufficient():
    client = Client()
    text = 'Цена машины.'
    previous = prior(text=text, quote=text, entity='Автомобиль', claim='Цена машины')
    assert compare_new(client, NEW, TEXT, [previous], {OLD: text})[1] == []
    assert [call[0] for call in client.calls] == ['extract']
