"""Offline Responses and budget integration tests on synthetic Markdown."""
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import json
from multiprocessing import get_context
from pathlib import Path

import httpx
import pytest

from .audit import audit, main
from .audit_openai import OpenAIConfig, _numbered_evidence, _result, compare_candidates


@pytest.fixture
def scenario(tmp_path, monkeypatch):
    vault = tmp_path / 'vault'
    scope = vault / 'ideas'
    scope.mkdir(parents=True)
    (scope / 'a.md').write_text('---\ntitle: metadata-secret\n---\nProject Astra has budget 8 rubles.')
    (scope / 'b.md').write_text('Project Astra has budget 12 rubles.')
    monkeypatch.setenv('ZATEYA_AUDIT_OPENAI_KEY', 'unit-test-placeholder')
    expires = (datetime.now(timezone.utc) + timedelta(days=1)).strftime('%Y-%m-%dT%H:%M:%SZ')
    return vault, [
        str(vault), '--scope', 'ideas', '--openai', '--model', 'test-model',
        '--input-usd-per-million', '1', '--output-usd-per-million', '1',
        '--budget-usd', '0.02', '--expires-at', expires,
        '--budget-db', str(tmp_path / 'state.sqlite3'),
    ]


def reply(**changes):
    result = {
        'classification': 'conflict',
        'reason': 'Both excerpts claim different full budgets.',
        'citations': [
            {'ref': 'A', 'quote': 'Project Astra has budget 8 rubles.'},
            {'ref': 'B', 'quote': 'Project Astra has budget 12 rubles.'},
        ],
    }
    result.update(changes)
    return {
        'status': 'completed',
        'output': [{'type': 'message', 'role': 'assistant', 'status': 'completed',
                    'content': [{'type': 'output_text', 'text': json.dumps(result)}]}],
        'usage': {'input_tokens': 200, 'output_tokens': 100, 'total_tokens': 300},
    }


def run(args, capsys, handler):
    code = main(args, transport=httpx.MockTransport(handler))
    captured = capsys.readouterr()
    assert code == 0, captured.err
    return json.loads(captured.out)


def set_arg(args, key, value):
    copy = list(args)
    copy[copy.index(key) + 1] = str(value)
    return copy


def test_opt_in_and_exact_grounded_citations(scenario, capsys):
    vault, args = scenario
    calls = []

    def handler(request):
        calls.append(request)
        assert str(request.url) == 'https://api.openai.com/v1/responses'
        assert request.headers['authorization'] == 'Bearer unit-test-placeholder'
        request_body = json.loads(request.content)
        assert request_body['store'] is False
        assert request_body['service_tier'] == 'default'
        assert request_body['text']['format']['strict'] is True
        assert request_body['text']['format']['schema']['properties']['citations']['type'] == 'array'
        assert isinstance(json.loads(request_body['input'])['A'], str)
        assert request_body['max_output_tokens'] <= 1024
        assert not request_body.get('tools')
        assert 'metadata-secret' not in request.content.decode()
        assert 'ideas/a.md' not in request.content.decode()
        assert 'obsidian://' not in request.content.decode()
        assert 'Project Astra has budget 8 rubles.' in request.content.decode()
        return httpx.Response(200, json=reply())

    local = run(args[:3], capsys, handler)
    assert calls == []
    assert 'budget' not in local
    assert not (vault.parent / 'state.sqlite3').exists()
    report = run(args, capsys, handler)
    assert len(calls) == 1
    assert len(report['conflicts'][0]['citations']) == 2
    assert report['conflicts'][0]['citations'][0]['path'] == 'ideas/a.md'
    assert 'evidence_id' not in report['conflicts'][0]['citations'][0]
    assert report['requests'] == 1
    assert report['budget']['spent_micro_usd'] == 300
    assert report['budget']['reserved_micro_usd'] == 0
    assert report['input_tokens'] == 200
    assert report['output_tokens'] == 100
    assert report['estimated_micro_usd'] == 300
    assert report['unknown_usage_requests'] == 0
    assert report['model'] == 'test-model'
    again = run(args, capsys, handler)
    assert again['estimated_micro_usd'] == 300
    assert again['budget']['spent_micro_usd'] == 600


def _numbered_run(scenario, handler):
    vault, args = scenario
    config = OpenAIConfig(
        'test-model', 'unit-test-placeholder', Decimal('1'), Decimal('1'), Decimal('0.02'),
        datetime.now(timezone.utc) + timedelta(days=1), Path(args[-1]), numbered_evidence=True,
    )
    return compare_candidates(vault, 'ideas', audit(vault, 'ideas'), config,
                              transport=httpx.MockTransport(handler))


def test_numbered_fragments_and_strict_schema(scenario):
    vault, _ = scenario
    excerpt_a = ('# Заголовок г. Твери.\r\n'
                 '  В г. Твери выбрали  А. С. Пушкина, т. е. лекцию. Следующая  фраза!\t«Финал?»\n'
                 '\nСтрока без знака\n')
    excerpt_b = '# Заголовок\nВ г. Твери выбрали другой вариант.\nОткрытие утром.'
    (vault / 'ideas/a.md').write_bytes(excerpt_a.encode())
    (vault / 'ideas/b.md').write_bytes(excerpt_b.encode())
    expected = {
        'A': {'A1': '# Заголовок г. Твери.', 'A2': 'В г. Твери выбрали  А. С. Пушкина, т. е. лекцию.',
              'A3': 'Следующая  фраза!', 'A4': '«Финал?»', 'A5': 'Строка без знака'},
        'B': {'B1': '# Заголовок', 'B2': 'В г. Твери выбрали другой вариант.', 'B3': 'Открытие утром.'},
    }

    def handler(request):
        body = json.loads(request.content)
        assert json.loads(body['input']) == expected
        assert body['text']['format']['strict'] is True
        citations = body['text']['format']['schema']['properties']['citations']
        assert citations == {
            'type': 'object', 'additionalProperties': False, 'required': ['A', 'B'],
            'properties': {ref: {'type': 'string', 'enum': list(fragments)} for ref, fragments in expected.items()},
        }
        assert 'ideas/a.md' not in request.content.decode()
        return httpx.Response(200, json=reply(citations={'A': 'A2', 'B': 'B2'}))

    report = _numbered_run(scenario, handler)
    assert report['stop_reason'] is None
    assert report['requests'] == 1
    citations = report['conflicts'][0]['citations']
    assert [citation['evidence_id'] for citation in citations] == ['A2', 'B2']
    assert [citation['quote'] for citation in citations] == [expected['A']['A2'], expected['B']['B2']]
    assert citations[0]['quote'] in excerpt_a and citations[1]['quote'] in excerpt_b
    assert report['budget']['spent_micro_usd'] == 300
    assert report['budget']['reserved_micro_usd'] == 0


@pytest.mark.parametrize('citations', [
    {'A': 'A999', 'B': 'B1'}, {'A': 'B1', 'B': 'A1'}, {'A': 'A1', 'B': 'A1'},
    {'A': 'A1'}, {'A': 'A1', 'B': 'B1', 'C': 'C1'}, {'A': 1, 'B': 'B1'},
    {'A': 'Project Astra has budget 8 rubles.', 'B': 'B1'},
    [{'ref': 'A', 'quote': 'Project Astra has budget 8 rubles.'},
     {'ref': 'B', 'quote': 'Project Astra has budget 12 rubles.'}],
])
def test_numbered_rejects_invalid_ids_without_retry(scenario, citations):
    vault, _ = scenario
    (vault / 'ideas/z.md').write_text('Project Astra budget is unknown.')
    report = _numbered_run(scenario, lambda _: httpx.Response(200, json=reply(citations=citations)))
    assert report['stop_reason'] == 'invalid_evidence_ids'
    assert report['requests'] == 1
    assert report['incomplete']
    assert report['conflicts'] == []
    assert report['budget']['spent_micro_usd'] == 300
    assert report['budget']['reserved_micro_usd'] == 0


@pytest.mark.parametrize('kind, reason', [
    ('missing_citations', 'invalid_evidence_ids'),
    ('duplicate_id', 'invalid_response_structure'),
    ('refusal', 'response_refusal'),
    ('classification', 'invalid_response_assessment'),
    ('changed_source', 'changed_source'),
])
def test_numbered_distinguishes_safe_failures(scenario, kind, reason):
    vault, _ = scenario

    def handler(request):
        answer = reply(citations={'A': 'A1', 'B': 'B1'})
        content = answer['output'][0]['content']
        if kind == 'missing_citations':
            result = json.loads(content[0]['text'])
            del result['citations']
            content[0]['text'] = json.dumps(result)
        if kind == 'duplicate_id':
            content[0]['text'] = '{"classification":"conflict","reason":"private", "citations":{"A":"A1","A":"A1","B":"B1"}}'
        if kind == 'refusal':
            content[0] = {'type': 'refusal', 'refusal': 'private response'}
        if kind == 'classification':
            answer = reply(classification='private response', citations={'A': 'A1', 'B': 'B1'})
        if kind == 'changed_source':
            (vault / 'ideas/a.md').write_text('Changed')
        return httpx.Response(200, json=answer)

    report = _numbered_run(scenario, handler)
    assert report['stop_reason'] == reason
    assert report['requests'] == 1
    assert report['budget']['spent_micro_usd'] == 300
    assert report['conflicts'] == []
    assert 'private' not in json.dumps(report)


def test_numbered_still_checks_exact_excerpt_substrings(scenario):
    vault, _ = scenario
    pair = audit(vault, 'ideas')['candidates'][0]
    evidence = _numbered_evidence(pair)
    evidence['A']['A1'] = 'fabricated quote'
    assessment, stop = _result(reply(citations={'A': 'A1', 'B': 'B1'}), pair, evidence)
    assert assessment is None
    assert stop == 'invalid_evidence_quote'


@pytest.mark.parametrize('kind', ['invented_quote', 'wrong_ref', 'same_ref', 'replaced',
                                 'refusal', 'missing_usage', 'incomplete', 'timeout', 'redirect', 'tier',
                                 'zero_output', 'overlong_output'])
def test_unconfirmed_or_uncertain_result(scenario, capsys, kind):
    vault, args = scenario
    calls = []
    # Keep a later candidate available even when the first response fails.
    (vault / 'ideas/z.md').write_text('Project Astra budget is unknown.')

    def handler(request):
        calls.append(request)
        if kind == 'timeout':
            raise httpx.ReadTimeout('private server body')
        if kind == 'redirect':
            return httpx.Response(307, headers={'location': 'https://example.invalid/'})
        answer = reply()
        if kind == 'invented_quote':
            answer = reply(citations=[{'ref': 'A', 'quote': 'Invented.'},
                                      {'ref': 'B', 'quote': 'Project Astra has budget 12 rubles.'}])
        if kind == 'wrong_ref':
            answer = reply(citations=[{'ref': 'B', 'quote': 'Project Astra has budget 8 rubles.'},
                                      {'ref': 'A', 'quote': 'Project Astra has budget 12 rubles.'}])
        if kind == 'same_ref':
            answer = reply(citations=[{'ref': 'A', 'quote': 'Project Astra has budget 8 rubles.'}] * 2)
        if kind == 'replaced':
            (vault / 'ideas/a.md').write_text('Changed')
        if kind == 'refusal':
            answer['output'][0]['content'] = [{'type': 'refusal', 'refusal': 'private response'}]
        if kind == 'missing_usage':
            answer['usage'].pop('output_tokens')
        if kind in {'zero_output', 'overlong_output'}:
            output_tokens = 0 if kind == 'zero_output' else 1025
            answer['usage'].update(output_tokens=output_tokens, total_tokens=200 + output_tokens)
        if kind == 'tier':
            answer['service_tier'] = 'priority'
        if kind == 'incomplete':
            answer['status'] = 'incomplete'
        return httpx.Response(200, json=answer)

    report = run(args, capsys, handler)
    assert report['conflicts'] == []
    assert report['incomplete']
    assert len(calls) == report['requests'] == 1
    assert 'private' not in json.dumps(report)
    if kind in {'timeout', 'missing_usage', 'redirect', 'tier', 'zero_output', 'overlong_output'}:
        assert report['unknown_usage_requests'] == 1
        assert report['input_tokens'] == report['output_tokens'] == report['estimated_micro_usd'] == 0
        assert report['budget']['reserved_micro_usd'] > 0
    else:
        assert report['budget']['spent_micro_usd'] == 300
        assert report['estimated_micro_usd'] == 300
        assert report['unknown_usage_requests'] == 0


@pytest.mark.parametrize('classification', ['changed', 'context', 'uncertain', 'consistent'])
def test_other_assessments(scenario, capsys, classification):
    _, args = scenario
    report = run(args, capsys, lambda request: httpx.Response(200, json=reply(classification=classification)))
    assert report['conflicts'] == []
    assert report['assessments'][0]['classification'] == classification


def test_expired_insufficient_and_invalid_configuration(scenario, capsys, monkeypatch):
    vault, args = scenario
    calls = []

    def handler(request):
        calls.append(request)
        return httpx.Response(200, json=reply())

    for options, reason in [
        (set_arg(args, '--expires-at', '2000-01-01T00:00:00Z'), 'expired'),
        (set_arg(args, '--budget-usd', '0.000001'), 'budget_exhausted'),
    ]:
        report = run(options, capsys, handler)
        assert report['stop_reason'] == reason
        assert report['requests'] == 0
        assert report['incomplete']
    for options in [
        set_arg(args, '--budget-db', vault / 'state.sqlite3'),
        set_arg(args, '--budget-db', vault.parent / 'missing' / 'state.sqlite3'),
        set_arg(args, '--input-usd-per-million', 'NaN'),
        set_arg(args, '--input-usd-per-million', '1__000'),
        set_arg(args, '--input-usd-per-million', '1e__3'),
        set_arg(args, '--input-usd-per-million', ' 1'),
        set_arg(args, '--output-usd-per-million', '1 '),
        set_arg(args, '--budget-usd', '０.００１'),
        set_arg(args, '--output-usd-per-million', '0'),
        set_arg(args, '--budget-usd', '-1'),
        set_arg(args, '--expires-at', '2050-01-01'),
        [*args, '--model', 'different-model'],
        [*args, '--budget-usd=1'],
        [*args, '--scope=other'],
        [*args[:3], '--op', *args[4:]],
    ]:
        assert main(options, transport=httpx.MockTransport(handler)) == 2
        capsys.readouterr()
    monkeypatch.delenv('ZATEYA_AUDIT_OPENAI_KEY')
    assert main(args, transport=httpx.MockTransport(handler)) == 2
    assert calls == []


def test_uncertain_reserve_persists_across_model_and_limit_changes(scenario, capsys):
    _, args = scenario
    report = run(args, capsys, lambda request: (_ for _ in ()).throw(httpx.ReadTimeout('timeout')))
    reserved = report['budget']['reserved_micro_usd']
    assert reserved > 0
    args = set_arg(args, '--model', 'another-model')
    args = set_arg(args, '--budget-usd', f'{reserved / 1_000_000:.6f}')
    report = run(args, capsys, lambda request: pytest.fail('unexpected request'))
    assert report['stop_reason'] == 'budget_exhausted'
    assert report['budget']['reserved_micro_usd'] == reserved


def test_two_processes_cannot_reserve_the_same_budget(scenario):
    from .audit import audit
    from .audit_openai import OpenAIConfig
    from decimal import Decimal
    from pathlib import Path

    vault, args = scenario
    config = OpenAIConfig(
        model='test-model', key='unit-test-placeholder',
        input_rate=Decimal('1'), output_rate=Decimal('1'),
        budget_usd=Decimal('0.009'), expires_at=datetime.now(timezone.utc) + timedelta(days=1),
        budget_db=Path(args[-1]),
    )
    local = audit(vault, 'ideas')
    ctx = get_context('fork')
    entered = ctx.Event()
    release = ctx.Event()
    result_queue = ctx.Queue()

    def handler(request):
        entered.set()
        assert release.wait(5)
        return httpx.Response(200, json=reply())

    def work(name, transport):
        result_queue.put((name, compare_candidates(vault, 'ideas', local, config, transport=transport)))

    first = ctx.Process(target=work, args=('first', httpx.MockTransport(handler)))
    second = ctx.Process(target=work, args=(
        'second', httpx.MockTransport(lambda request: pytest.fail('double spending'))))
    first.start()
    try:
        assert entered.wait(5)
        second.start()
        name, result = result_queue.get(timeout=5)
        assert name == 'second'
        assert result['stop_reason'] == 'budget_exhausted'
        second.join(5)
        assert second.exitcode == 0
    finally:
        release.set()
        first.join(5)
        if first.is_alive():
            first.terminate()
            first.join()
        if second.is_alive():
            second.terminate()
            second.join()
    assert first.exitcode == 0
    name, result = result_queue.get(timeout=5)
    assert name == 'first'
    assert result['requests'] == 1


@pytest.mark.parametrize('open_end,meta_end,close_end', [
    ('\r', '\r', '\r'),
    ('\r\n', '\r', '\n'),
    ('\n', '\r', '\r\n'),
])
def test_mixed_frontmatter_line_breaks_do_not_leak(scenario, capsys, open_end, meta_end, close_end):
    vault, args = scenario
    excerpt = 'Project Astra has budget 8 rubles.\rExtra line\r'
    (vault / 'ideas/a.md').write_bytes(
        ('---' + open_end + 'private: secret-marker' + meta_end + '---' + close_end + excerpt).encode()
    )

    def handler(request):
        body = json.loads(request.content)
        assert 'secret-marker' not in request.content.decode()
        assert json.loads(body['input'])['A'] == excerpt
        return httpx.Response(200, json=reply())

    report = run(args, capsys, handler)
    assert report['requests'] == 1
    assert len(report['conflicts']) == 1


@pytest.mark.parametrize('option,value', [
    ('--input-usd-per-million', '1e0'),
    ('--output-usd-per-million', '1.0'),
    ('--budget-usd', '2E-2'),
])
def test_supported_ascii_decimal_notation(scenario, capsys, option, value):
    _, args = scenario
    report = run(set_arg(args, option, value), capsys, lambda _: httpx.Response(200, json=reply()))
    assert report['estimated_micro_usd'] == 300
