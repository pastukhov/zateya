"""Exercise the synthetic audit pilot with a fake Responses transport."""
from datetime import datetime, timedelta, timezone
import json
from math import comb

import httpx
import pytest

from . import audit_pilot
from .audit_budget import Budget
from .audit_fixtures import DATASETS


def test_local_fixture_report(capsys, monkeypatch):
    monkeypatch.setattr(audit_pilot, 'compare_candidates', lambda *args, **kwargs: pytest.fail('Paid call'))
    assert audit_pilot.main([]) == 0
    captured = capsys.readouterr()
    report = json.loads(captured.out)
    assert report['mode'] == 'local'
    assert report['status'] == 'complete'
    assert 'budget' not in report
    for name, dataset in DATASETS.items():
        notes = dataset['notes']
        conflicts = {tuple(sorted(pair)) for pair in dataset['conflicts']}
        changed = {tuple(sorted(pair)) for pair in dataset['changed']}
        for content in notes.values():
            assert content not in captured.out
        local = report['datasets'][name]
        assert 'models' not in local
        assert local['note_count'] == len(notes)
        assert local['retrieval']['scanned_files'] == len(notes)
        for stage in ('audit', 'reranked'):
            assert local[stage]['read_files'] == len(notes)
            assert local[stage]['possible_pairs'] == comb(len(notes), 2)
            assert len(local[stage]['candidate_pairs']) <= 20
            assert local[stage]['elapsed_ms'] >= 0
        assert len(local['reranked']['candidate_pairs']) <= local['reranked']['pool_pairs'] <= 100
        for stage in ('retrieval', 'audit', 'reranked'):
            for label, expected in (('conflicts', conflicts), ('changed', changed)):
                selection = local[stage][label]
                hits, misses = map(lambda pairs: {tuple(pair) for pair in pairs},
                                   (selection['hits'], selection['misses']))
                assert not hits & misses
                assert hits | misses == expected
                assert selection['expected'] == len(expected)
            implicit = dataset['implicit']
            expected_implicit = list(sorted(implicit)) in local[stage]['conflicts']['hits'] if implicit else None
            assert local[stage]['implicit_found'] == expected_implicit
    assert 'obsidian://' not in captured.out
    assert 'zateya-audit-pilot-' not in captured.out


def test_cosine_reranking_is_stable_and_bounded(monkeypatch):
    protected = [[{'content': f'винт {i}'}, {'content': f'гвоздь {i}'}] for i in range(10)]
    unmatched = [[{'content': f'игла {i}'}, {'content': f'шило {i}'}] for i in range(7)]
    unmatched.append([{'content': '123'}, {'content': '456'}])
    matched = [
        [{'content': 'стена'}, {'content': 'стена'}],
        [{'content': 'сумка'}, {'content': 'сумка ремень'}],
        [{'content': 'крыша'}, {'content': 'крыша'}],
        [{'content': 'ремень'}, {'content': 'ремень сумка'}],
    ]
    pairs = protected + unmatched + matched
    assert audit_pilot._cosine(protected[0]) == audit_pilot._cosine(unmatched[-1]) == 0
    coverage = dict(max_pairs=100, returned_pairs=22, matched_pairs=22, truncated=False)
    original = dict(candidates=pairs, coverage=coverage)
    result = audit_pilot._rerank(original)
    expected = protected + [matched[i] for i in (0, 2, 1, 3)] + unmatched[:6]
    assert result['candidates'] == expected
    assert len({id(pair) for pair in result['candidates']}) == 20
    assert result['coverage'] == dict(max_pairs=20, returned_pairs=20, matched_pairs=22, truncated=True)
    monkeypatch.setattr(audit_pilot, '_MAX_PAIRS', 30)
    result = audit_pilot._rerank(original)
    assert len(result['candidates']) == 22
    assert not result['coverage']['truncated']
    assert original['coverage'] == dict(max_pairs=100, returned_pairs=22, matched_pairs=22, truncated=False)
    assert original['candidates'] == protected + unmatched + matched


def test_live_uses_reranking_independent_of_ground_truth(scenario, tmp_path, capsys, monkeypatch):
    _, _, args = scenario
    monkeypatch.setattr(audit_pilot, '_MAX_PAIRS', 1)
    notes = {'a.md': 'Встреча [[b]]', 'b.md': 'Архив фотографии',
             'c.md': 'Смотровая башня 1', 'd.md': 'Смотровая башня 2'}
    dataset = dict(notes=notes, conflicts=(('a.md', 'b.md'),), changed=(), implicit=None)
    relabelled = dict(dataset, conflicts=(('c.md', 'd.md'),))
    first, _ = audit_pilot._local(tmp_path / 'first', dataset)
    second, _ = audit_pilot._local(tmp_path / 'second', relabelled)
    for stage, pair in (('audit', ('a.md', 'b.md')), ('reranked', ('c.md', 'd.md'))):
        assert first[stage]['candidate_pairs'] == second[stage]['candidate_pairs'] == [pair]
    monkeypatch.setattr(audit_pilot, 'DATASETS', {'example': dataset})
    calls = []

    def handler(request):
        body = json.loads(request.content)
        excerpts = _numbered_input(body)
        calls.append(excerpts)
        return _response(excerpts, 'consistent')

    assert audit_pilot.main(args, transport=httpx.MockTransport(handler)) == 0
    report = json.loads(capsys.readouterr().out)
    assert calls == [{'A': {'A1': notes['c.md']}, 'B': {'B1': notes['d.md']}}] * 2
    for metrics in report['datasets']['example']['models'].values():
        assert metrics['conflicts']['selection_misses'] == [['a.md', 'b.md']]
        assert metrics['requests'] == 1
        assert metrics['scope_incomplete']


@pytest.fixture
def scenario(tmp_path, monkeypatch):
    datasets = {}
    for name in ('one', 'two', 'control'):
        files = ['a.md', 'b.md'] if name == 'control' else ['a.md', 'b.md', 'c.md', 'd.md']
        notes = {filename: f'Общий проект {name}, идентификатор {filename.removesuffix(".md")}.\nВторая запись.'
                 for filename in files}
        conflicts = () if name == 'control' else (('a.md', 'b.md'),)
        changed = () if name == 'control' else (('c.md', 'd.md'),)
        datasets[name] = dict(notes=notes, conflicts=conflicts, changed=changed,
                              implicit=conflicts[0] if conflicts else None)
    monkeypatch.setattr(audit_pilot, 'DATASETS', datasets)
    monkeypatch.setattr(audit_pilot, '_EXPIRES_AT', datetime.now(timezone.utc) + timedelta(days=1))
    monkeypatch.setenv('ZATEYA_AUDIT_OPENAI_KEY', 'unit-pilot-key')
    db = tmp_path / 'pilot.sqlite3'
    return datasets, db, ['--live', '--budget-db', str(db)]


def _numbered_input(body):
    excerpts = json.loads(body['input'])
    assert list(excerpts) == ['A', 'B']
    fmt = body['text']['format']
    assert fmt['type'] == 'json_schema' and fmt['strict'] is True
    schema = fmt['schema']['properties']['citations']
    assert schema['type'] == 'object' and schema['additionalProperties'] is False
    assert set(schema['required']) == {'A', 'B'}
    for ref, phrases in excerpts.items():
        assert phrases
        assert list(phrases) == [f'{ref}{number}' for number in range(1, len(phrases) + 1)]
        assert schema['properties'][ref] == {'type': 'string', 'enum': list(phrases)}
    return excerpts


def _response(excerpts, classification, *, invalid_id=False):
    citations = {ref: next(reversed(phrases)) for ref, phrases in excerpts.items()}
    if invalid_id:
        citations['A'] = 'Unverifiable evidence ID from model'
    result = dict(classification=classification, reason='Private model response', citations=citations)
    return httpx.Response(200, json=dict(
        status='completed', usage=dict(input_tokens=100, output_tokens=20, total_tokens=120),
        output=[dict(type='message', role='assistant', status='completed',
                     content=[dict(type='output_text', text=json.dumps(result))])],
    ))


def test_live_models_receive_same_pairs_and_share_budget(scenario, capsys):
    datasets, db, args = scenario
    inputs = {model: [] for model in ('gpt-5.4-mini', 'gpt-5.4')}
    known = {content.splitlines()[0]: (name, filename) for name, fixture in datasets.items()
             for filename, content in fixture['notes'].items()}

    def handler(request):
        body = json.loads(request.content)
        assert request.headers['Authorization'] == 'Bearer unit-pilot-key'
        assert body['store'] is False
        model = body.pop('model')
        inputs[model].append(body)
        excerpts = _numbered_input(body)
        names, filenames = zip(*(known[next(iter(phrases.values()))] for phrases in excerpts.values()))
        assert len(set(names)) == 1
        pair = tuple(sorted(filenames))
        fixture = datasets[names[0]]
        classification = 'consistent'
        if pair in fixture['changed']:
            classification = 'changed'
        if model == 'gpt-5.4' and pair in fixture['conflicts']:
            classification = 'conflict'
        if model == 'gpt-5.4-mini' and (pair == ('a.md', 'c.md') or names[0] == 'control'):
            classification = 'conflict'
        return _response(excerpts, classification)

    assert audit_pilot.main(args, transport=httpx.MockTransport(handler)) == 0
    captured = capsys.readouterr()
    report = json.loads(captured.out)
    assert inputs['gpt-5.4-mini'] == inputs['gpt-5.4']
    assert len(inputs['gpt-5.4']) == 13
    assert report['status'] == 'complete'
    for name in datasets:
        models = report['datasets'][name]['models']
        mini, full = models['gpt-5.4-mini'], models['gpt-5.4']
        assert mini['estimated_micro_usd'] == mini['requests'] * 165
        assert full['estimated_micro_usd'] == full['requests'] * 550
        for model in models.values():
            assert model['status'] == 'complete'
            assert model['exact_citation_pairs'] == model['processed_pairs'] == model['requests']
            assert model['nonexact_citation_pairs'] == model['unprocessed_pairs'] == []
            assert all(item['evidence_ids'] == ['A2', 'B2'] and item['exact_citations']
                       for item in model['classifications'])
            assert model['input_tokens'] == model['requests'] * 100
            assert model['output_tokens'] == model['requests'] * 20
            assert model['changed']['false_positives'] == []
            assert model['conflicts']['selection_misses'] == []
        if datasets[name]['conflicts']:
            assert mini['conflicts']['model_misses'] == [['a.md', 'b.md']]
            assert mini['conflicts']['false_positives'] == [['a.md', 'c.md']]
            assert mini['implicit_status'] == 'consistent'
            assert full['conflicts']['found'] == [['a.md', 'b.md']]
            assert full['implicit_status'] == 'conflict'
            assert full['conflicts']['model_misses'] == full['conflicts']['false_positives'] == []
            assert mini['changed']['found'] == full['changed']['found'] == [['c.md', 'd.md']]
        else:
            assert mini['conflicts']['false_positives'] == [['a.md', 'b.md']]
            assert full['conflicts']['false_positives'] == []
    assert report['budget']['spent_micro_usd'] == 13 * (165 + 550)
    assert report['budget']['reserved_micro_usd'] == 0
    assert report['budget']['limit_micro_usd'] == 1_996_518
    assert db.is_file()
    assert 'unit-pilot-key' not in captured.out
    assert 'Private model response' not in captured.out
    assert 'Общий проект' not in captured.out
    assert 'Вторая запись' not in captured.out
    assert str(db) not in captured.out


def test_selection_misses_distinguished_from_model_misses(scenario, capsys, monkeypatch):
    monkeypatch.setattr(audit_pilot, '_MAX_PAIRS', 1)
    _, _, args = scenario

    def handler(request):
        return _response(_numbered_input(json.loads(request.content)), 'consistent')

    assert audit_pilot.main(args, transport=httpx.MockTransport(handler)) == 0
    report = json.loads(capsys.readouterr().out)
    for name in ('one', 'two'):
        local = report['datasets'][name]
        for metrics in local['models'].values():
            for label in ('conflicts', 'changed'):
                assert metrics[label]['selection_misses'] == local['reranked'][label]['misses']
                assert metrics[label]['model_misses'] == local['reranked'][label]['hits']
                assert not metrics[label]['unprocessed']
            assert metrics['scope_incomplete']


@pytest.mark.parametrize('kind', ['timeout', 'invalid_id'])
def test_stop_after_first_failure(scenario, capsys, kind):
    _, _, args = scenario
    calls = []

    def handler(request):
        body = json.loads(request.content)
        calls.append(body)
        if kind == 'timeout':
            raise httpx.ReadTimeout('Private server error')
        return _response(_numbered_input(body), 'consistent', invalid_id=True)

    assert audit_pilot.main(args, transport=httpx.MockTransport(handler)) == 1
    captured = capsys.readouterr()
    report = json.loads(captured.out)
    assert report['status'] == 'incomplete'
    first = report['datasets']['one']['models']['gpt-5.4-mini']
    assert first['status'] == 'incomplete'
    assert first['requests'] == len(calls) == 1
    assert first['processed_pairs'] == first['exact_citation_pairs'] == 0
    assert first['unverified_requests'] == 1
    assert first['conflicts']['unprocessed'] == [['a.md', 'b.md']]
    assert first['conflicts']['model_misses'] == []
    assert report['datasets']['one']['models']['gpt-5.4']['status'] == 'not_run'
    assert report['datasets']['control']['models']['gpt-5.4-mini']['status'] == 'not_run'
    if kind == 'timeout':
        assert first['stop_reason'] == 'request_failed'
        assert first['unknown_usage_requests'] == 1
        assert report['budget']['reserved_micro_usd'] > 0
        assert report['budget']['spent_micro_usd'] == 0
    else:
        assert first['stop_reason'] == 'invalid_evidence_ids'
        assert report['budget']['reserved_micro_usd'] == 0
        assert report['budget']['spent_micro_usd'] == 165
    for text in ('Private server error', 'Private model response', 'Unverifiable evidence ID from model'):
        assert text not in captured.out


def test_shared_budget_blocks_later_model(scenario, capsys, tmp_path):
    _, db, args = scenario
    # Leave enough for the mini model, but less than the full model's reserve.
    with Budget(tmp_path / 'other-vault', db, 1_996_518, audit_pilot._EXPIRES_AT) as budget:
        reservation, stop = budget.reserve(1_982_518)
        assert stop is None
        budget.settle(reservation, 1_982_518)
    models = []

    def handler(request):
        body = json.loads(request.content)
        models.append(body['model'])
        return _response(_numbered_input(body), 'consistent')

    assert audit_pilot.main(args, transport=httpx.MockTransport(handler)) == 1
    report = json.loads(capsys.readouterr().out)
    first = report['datasets']['one']['models']
    assert first['gpt-5.4-mini']['status'] == 'complete'
    assert first['gpt-5.4']['stop_reason'] == 'budget_exhausted'
    assert models == ['gpt-5.4-mini'] * 6
    assert report['budget']['spent_micro_usd'] == 1_982_518 + 6 * 165
    assert report['budget']['reserved_micro_usd'] == 0
    assert report['datasets']['two']['models']['gpt-5.4-mini']['status'] == 'not_run'


def test_fixed_deadline_and_cli_guardrails(capsys, monkeypatch, tmp_path):
    assert audit_pilot._EXPIRES_AT == datetime(2026, 12, 31, tzinfo=timezone.utc)
    monkeypatch.delenv('ZATEYA_AUDIT_OPENAI_KEY', raising=False)
    transport = httpx.MockTransport(lambda request: pytest.fail('Unexpected request'))
    for args in (['--live'], ['--live', '--budget-db', 'relative.db'], ['/unused-vault'],
                 ['--budget-db', str(tmp_path / 'db')], ['--live', '--budget-db', str(tmp_path / 'db')]):
        with pytest.raises(SystemExit) as exc:
            audit_pilot.main(args, transport=transport)
        assert exc.value.code == 2
        assert not capsys.readouterr().out
    assert not list(tmp_path.iterdir())


def test_expired_pilot_never_calls_transport(scenario, capsys, monkeypatch):
    _, _, args = scenario
    monkeypatch.setattr(audit_pilot, '_EXPIRES_AT', datetime(2000, 1, 1, tzinfo=timezone.utc))
    transport = httpx.MockTransport(lambda request: pytest.fail('Unexpected request'))
    assert audit_pilot.main(args, transport=transport) == 1
    report = json.loads(capsys.readouterr().out)
    assert report['status'] == 'incomplete'
    assert report['datasets']['one']['models']['gpt-5.4-mini']['stop_reason'] == 'expired'
    assert report['budget']['spent_micro_usd'] == report['budget']['reserved_micro_usd'] == 0


def test_unavailable_budget_stops_experiment(scenario, capsys, tmp_path):
    transport = httpx.MockTransport(lambda request: pytest.fail('Unexpected request'))
    args = ['--live', '--budget-db', str(tmp_path / 'missing' / 'db.sqlite3')]
    assert audit_pilot.main(args, transport=transport) == 1
    captured = capsys.readouterr()
    report = json.loads(captured.out)
    assert report['status'] == 'incomplete'
    assert report['budget'] is None
    assert report['datasets']['one']['models']['gpt-5.4-mini']['stop_reason'] == 'comparison_failed'
    assert report['datasets']['one']['models']['gpt-5.4']['status'] == 'not_run'
    assert str(tmp_path) not in captured.out
