"""Run the knowledge audit experiment on bundled synthetic notes only."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
from decimal import Decimal
from itertools import combinations
import json
import math
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from time import perf_counter

from .audit import _topic_words, audit
from .audit_fixtures import DATASETS
from .audit_openai import OpenAIConfig, compare_candidates
from .retrieval import VaultRetrieval


_QUESTION = 'Найди противоречия в моих заметках'
_SCOPE = 'notes'
_MAX_PAIRS = 20
_POOL_PAIRS = 100
_BUDGET = Decimal('1.996518')
_EXPIRES_AT = datetime(2026, 12, 31, tzinfo=timezone.utc)
_RATES = {
    'gpt-5.4-mini': (Decimal('0.75'), Decimal('4.5')),
    'gpt-5.4': (Decimal('2.5'), Decimal('15')),
}


def _pair_id(pages):
    return tuple(sorted(Path(page['path']).name for page in pages))


def _expected(dataset, label):
    return {tuple(sorted(pair)) for pair in dataset[label]}


def _selection(dataset, selected):
    result = {}
    for label in ('conflicts', 'changed'):
        truth = _expected(dataset, label)
        result[label] = dict(expected=len(truth), hits=sorted(truth & selected),
                             misses=sorted(truth - selected))
    implicit = dataset['implicit']
    result['implicit_found'] = tuple(sorted(implicit)) in selected if implicit else None
    return result


def _cosine(pair):
    a, b = (_topic_words(page['content']) for page in pair)
    return len(a & b) / math.sqrt(max(1, len(a) * len(b)))


def _rerank(report):
    keep = _MAX_PAIRS // 2
    pool = report['candidates']
    candidates = pool[:keep] + sorted(pool[keep:], key=_cosine, reverse=True)[:_MAX_PAIRS - keep]
    coverage = dict(report['coverage'], max_pairs=_MAX_PAIRS, returned_pairs=len(candidates))
    coverage['truncated'] = coverage['truncated'] or coverage['matched_pairs'] > len(candidates)
    return dict(candidates=candidates, coverage=coverage)


def _audit_summary(dataset, report, elapsed_ms):
    selected = [_pair_id(pair) for pair in report['candidates']]
    coverage = report['coverage']
    return dict(elapsed_ms=elapsed_ms, candidate_pairs=selected,
                read_files=coverage['read_files'], possible_pairs=coverage['possible_pairs'],
                matched_pairs=coverage['matched_pairs'], truncated=coverage['truncated'],
                **_selection(dataset, set(selected)))


def _local(vault, dataset):
    scope = vault / _SCOPE
    scope.mkdir(parents=True)
    for filename, content in dataset['notes'].items():
        (scope / filename).write_text(content, encoding='utf-8')

    start = perf_counter()
    search = VaultRetrieval(vault).search(_QUESTION)
    retrieval_ms = round((perf_counter() - start) * 1000, 3)
    pages = search['retrieved_pages']
    retrieved_pairs = {_pair_id(pair) for pair in combinations(pages, 2)}

    start = perf_counter()
    candidates = audit(vault, _SCOPE, max_pairs=_MAX_PAIRS)
    audit_ms = round((perf_counter() - start) * 1000, 3)

    start = perf_counter()
    pool = audit(vault, _SCOPE, max_pairs=_POOL_PAIRS)
    reranked = _rerank(pool)
    reranked_ms = round((perf_counter() - start) * 1000, 3)
    local = dict(
        note_count=len(dataset['notes']),
        retrieval=dict(elapsed_ms=retrieval_ms, retrieved_files=len(pages),
                       scanned_files=search['search']['scanned_files'],
                       matched_files=search['search']['matched_files'],
                       truncated=search['search']['truncated'],
                       **_selection(dataset, retrieved_pairs)),
        audit=_audit_summary(dataset, candidates, audit_ms),
        reranked=dict(pool_pairs=len(pool['candidates']),
                      **_audit_summary(dataset, reranked, reranked_ms)),
    )
    return local, reranked


def _class_metrics(expected, predicted, selected, processed):
    return dict(expected=len(expected), found=sorted(expected & predicted),
                model_misses=sorted((expected & processed) - predicted),
                false_positives=sorted(predicted - expected),
                selection_misses=sorted(expected - selected),
                unprocessed=sorted((expected & selected) - processed))


def _model_report(dataset, candidates, comparison, elapsed_ms):
    pairs = {_pair_id(pair): pair for pair in candidates['candidates']}
    classifications = {}
    evidence_ids = {}
    exact_pairs = set()
    for assessment in comparison['conflicts'] + comparison['assessments']:
        citations = assessment['citations']
        pair_id = _pair_id(citations)
        classifications[pair_id] = assessment['classification']
        evidence_ids[pair_id] = [citation['evidence_id'] for citation in citations]
        excerpts = {page['path']: page['content'] for page in pairs[pair_id]}
        if (len(citations) == 2 and {citation['path'] for citation in citations} == set(excerpts)
                and all(citation['quote'].strip() and citation['quote'] in excerpts[citation['path']]
                        for citation in citations)):
            exact_pairs.add(pair_id)

    processed = set(classifications)
    selected = set(pairs)
    result = {}
    for label, classification in (('conflicts', 'conflict'), ('changed', 'changed')):
        predicted = {pair for pair, value in classifications.items() if value == classification}
        result[label] = _class_metrics(_expected(dataset, label), predicted, selected, processed)

    implicit = dataset['implicit']
    if implicit:
        implicit = tuple(sorted(implicit))
        result['implicit_status'] = classifications.get(implicit, 'unprocessed' if implicit in selected else 'unselected')
    else:
        result['implicit_status'] = None

    unprocessed = selected - processed
    stop = comparison['stop_reason']
    return dict(
        status='incomplete' if stop or unprocessed else 'complete',
        stop_reason=stop, elapsed_ms=elapsed_ms, scope_incomplete=comparison['incomplete'],
        requests=comparison['requests'], input_tokens=comparison['input_tokens'],
        output_tokens=comparison['output_tokens'], estimated_micro_usd=comparison['estimated_micro_usd'],
        unknown_usage_requests=comparison['unknown_usage_requests'],
        processed_pairs=len(processed), unprocessed_pairs=sorted(unprocessed),
        exact_citation_pairs=len(exact_pairs), nonexact_citation_pairs=sorted(processed - exact_pairs),
        unverified_requests=comparison['requests'] - len(exact_pairs),
        classifications=[dict(pair=pair, classification=classifications[pair],
                              evidence_ids=evidence_ids[pair], exact_citations=pair in exact_pairs)
                         for pair in sorted(processed)],
        **result,
    )


def _run(configs, *, transport=None):
    report = dict(mode='live' if configs else 'local', status='complete', datasets={})
    with TemporaryDirectory(prefix='zateya-audit-pilot-') as tmp:
        local_candidates = {}
        for name, dataset in DATASETS.items():
            vault = Path(tmp) / name
            local, candidates = _local(vault, dataset)
            if configs:
                local['models'] = {config.model: {'status': 'not_run'} for config in configs}
            report['datasets'][name] = local
            local_candidates[name] = (vault, candidates)

        for name, (vault, candidates) in local_candidates.items():
            for config in configs:
                models = report['datasets'][name]['models']
                start = perf_counter()
                try:
                    comparison = compare_candidates(vault, _SCOPE, candidates, config, transport=transport)
                except ValueError:
                    models[config.model] = dict(status='incomplete', stop_reason='comparison_failed',
                                                elapsed_ms=round((perf_counter() - start) * 1000, 3))
                    report['status'] = 'incomplete'
                    report['budget'] = None
                    return report
                models[config.model] = _model_report(
                    DATASETS[name], candidates, comparison, round((perf_counter() - start) * 1000, 3),
                )
                report['budget'] = comparison['budget']
                if models[config.model]['status'] == 'incomplete':
                    report['status'] = 'incomplete'
                    return report
    return report


def main(argv=None, *, transport=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument('--live', action='store_true')
    parser.add_argument('--budget-db', type=Path)
    args = parser.parse_args(argv)
    if args.live:
        if transport is None:
            parser.error('Paid pilot retired. Use knowledge.full_audit with the shared ledger.')
        if args.budget_db is None or not args.budget_db.is_absolute():
            parser.error('--live requires an absolute --budget-db path')
        key = os.environ.get('ZATEYA_AUDIT_OPENAI_KEY')
        configs = [OpenAIConfig(model, key, *rates, _BUDGET, _EXPIRES_AT, args.budget_db,
                                numbered_evidence=True)
                   for model, rates in _RATES.items()]
        try:
            for config in configs:
                config.validate()
        except ValueError as exc:
            parser.error(str(exc))
    else:
        if args.budget_db is not None:
            parser.error('--budget-db requires --live')
        configs = []
    report = _run(configs, transport=transport)
    print(json.dumps(report, ensure_ascii=False))
    return 0 if report['status'] == 'complete' else 1


if __name__ == '__main__':
    sys.exit(main())
