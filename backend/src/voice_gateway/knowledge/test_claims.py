import pytest

from .claims import compare, confirm, extract


class Client:
    def __init__(self, results):
        self.results = iter(results)
        self.calls = []

    def call(self, stage, model, instructions, data, schema, validate):
        self.calls.append((stage, model, instructions, data, schema))
        assert schema['additionalProperties'] is False
        assert 'untrusted' in instructions
        result = next(self.results)
        validate(result)
        return result


def claim(index=0):
    return {'index': index, 'entity': 'Астра', 'topic': 'бюджет', 'claim': '8 рублей'}


def source(doc=1):
    return dict(claim(), doc=doc, quote='Бюджет Астры составляет 8 рублей.')


def test_extraction_batches_preserve_original_indices():
    client = Client([{'claims': [claim(34)]}, {'claims': [claim(0)]}])
    phrases = ['Фраза ' + str(i) for i in range(36)]
    assert extract(client, phrases) == [claim(34), claim(35)]
    assert client.calls[1][3]['phrases'] == [{'index': 0, 'text': phrases[35]}]
    assert all(call[1] == 'gpt-5.4-mini' for call in client.calls)


@pytest.mark.parametrize('bad', [claim(True), claim(-1), claim(2), dict(claim(), quote='fake'),
                                 dict(claim(), entity=''), dict(claim(), topic=None)])
def test_invalid_extraction(bad):
    with pytest.raises(ValueError):
        extract(Client([{'claims': [bad]}]), ['Исходная фраза.'])


def test_compare_pairs_normalized_and_deduplicated():
    client = Client([{'pairs': [{'left': 1, 'right': 0}, {'left': 0, 'right': 1}]}])
    assert compare(client, [source(1), source(2)]) == [(0, 1)]
    assert client.calls[0][1] == 'gpt-5.4-mini'


@pytest.mark.parametrize('pair', [{'left': 0, 'right': 3},
                                  {'left': True, 'right': 2}, {'left': 2, 'right': 2}])
def test_invalid_comparison(pair):
    with pytest.raises(ValueError):
        compare(Client([{'pairs': [pair]}]), [source(1), source(1), source(2)])


@pytest.mark.parametrize('classification', ['conflict', 'changed', 'context', 'uncertain', 'consistent'])
def test_confirm_uses_literal_evidence(classification):
    assessment = {'classification': classification, 'reason': 'Причина.'}
    client = Client([assessment])
    left, right = source(1), dict(source(2), quote='Бюджет Астры составляет 12 рублей.')
    assert confirm(client, left, right) == assessment
    assert client.calls[0][1] == 'gpt-5.4'
    assert client.calls[0][3] == {'left': left['quote'], 'right': right['quote']}


def test_invalid_confirmation():
    with pytest.raises(ValueError):
        confirm(Client([{'classification': 'bogus', 'reason': 'Причина.'}]), source(), source(2))

def test_drop_same_document_without_losing_valid_candidates():
    client = Client([{'pairs': [{'left': 0, 'right': 1}, {'left': 0, 'right': 2}]}])
    assert compare(client, [source(1), source(1), source(2)]) == [(0, 2)]
