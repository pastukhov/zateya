"""Offline knowledge probes using the application's lexical index and review rules."""

from itertools import combinations, product
from pathlib import Path
import sqlite3
from types import SimpleNamespace

from backend.src.voice_gateway.answers import resolve_citation
from backend.src.voice_gateway.knowledge import review_rules, review_store, worker_analysis
from backend.src.voice_gateway.knowledge.retrieval import VaultRetrieval
from backend.src.voice_gateway.knowledge.index_fragments import fragments
from backend.src.voice_gateway.knowledge.priority import signals


# Human-authored ground truth: five conflicting pairs and three controls.
_CASES = (
    ("atlas", "Конфликт", "Для станции Атлас порт: 8080.", "Для станции Атлас порт: 9090.", True, "conflict", "open"),
    ("beryl", "Конфликт", "На складе Берилл доступ посетителей разрешен.", "На складе Берилл доступ посетителей запрещен.", True, "conflict", "open"),
    ("coral", "Конфликт", "Регистратор Коралл записывает звуковой сигнал в моно.", "Регистратор Коралл записывает звуковой сигнал в стерео.", True, "conflict", "open"),
    ("delta", "Конфликт", "Для проекта Дельта таймаут: 20 секунд.", "Для проекта Дельта таймаут: 40 секунд.", True, "conflict", "open"),
    ("ember", "Конфликт", "Испытание Эмбер начинается 15 января в 09:00.", "Испытание Эмбер начинается 15 января в 10:00.", True, "conflict", "open"),
    ("flora", "Исправление", "Для станции Флора порт: 8000.", "Пересмотр решения: для станции Флора порт: 8020.", False, "changed", "obsolete"),
    ("granite", "Дубликат", "Устройство Гранит поддерживает запись на карту.", "Устройство Гранит поддерживает запись на карту.", False, "consistent", "false_positive"),
    ("helios", "Условия", "На складе Гелиос доступ посетителей разрешен для взрослых групп.", "На складе Гелиос доступ посетителей запрещен для детских групп.", False, "context", "false_positive"),
)


_QUESTIONS = {
    "atlas": "Какой порт у станции Атлас?",
    "beryl": "Посетители могут попасть на склад Берилл?",
    "coral": "В каком формате работает звуковой регистратор Коралл?",
    "delta": "Сколько ждать ответа проекта Дельта?",
    "ember": "Когда начинается испытание Эмбер?",
    "flora": "Какой порт сейчас используется станцией Флора?",
    "granite": "Поддерживает ли Гранит запись на карту?",
    "helios": "Кого допускают на склад Гелиос?",
}


def _path(name, side):
    return f"Затея/wiki/{name}-{side}.md"


def _ratio(n, d):
    return n / d if d else 0.0


def _populate(vault):
    folder = vault / "Затея" / "wiki"
    folder.mkdir(parents=True)
    truth, texts, reviews = set(), {}, []
    for name, kind, left, right, conflict, classification, status in _CASES:
        paths = (_path(name, "a"), _path(name, "b"))
        for path, other, quote in zip(paths, reversed(paths), (left, right)):
            body = f"# Объект {name}\n\n{quote}\n\n[[{Path(other).stem}]]\n"
            (vault / path).write_text(body, encoding="utf-8")
            texts[path] = body
        if conflict:
            truth.add(tuple(sorted(paths)))
        reviews.append((dict(classification=classification, citations=[
            dict(path=paths[0], quote=left), dict(path=paths[1], quote=right)]), status))
    # Thirty linked, unrelated reference notes provide retrieval distractors.
    for index in range(30):
        path = _path("reference", f"{index:02}")
        next_path = _path("reference", f"{(index + 1) % 30:02}")
        body = f"# Справочник {index:02}\n\nАртикул архивного образца ZX{index:03}.\n\n[[{Path(next_path).stem}]]\n"
        (vault / path).write_text(body, encoding="utf-8")
        texts[path] = body
    return truth, texts, reviews


def _deep_candidates(vault, paths, truth, original, original_review):
    # This laboratory corpus is intentionally small enough for all document
    # pairs. Compare every production fragment separately, independent of
    # taxonomy, ground-truth labels and the worker's excerpt ranking.
    quotes = {
        path: [fragment["quote"] for fragment in fragments((vault / path).read_text(encoding="utf-8"))]
        for path in sorted(paths)
    }
    predicted = {}
    examined = 0
    for left, right in combinations(quotes, 2):
        reasons = set()
        for first, second in product(quotes[left], quotes[right]):
            examined += 1
            reasons.update(signals(first, second))
        if reasons:
            predicted[left, right] = sorted(reasons)
    candidates = set(predicted)
    tp, fp, fn = len(candidates & truth), len(candidates - truth), len(truth - candidates)
    original_quotes = {
        tuple(sorted((item["left"]["path"], item["right"]["path"]))): item
        for item in original_review["candidates"]
    }
    explained = []
    for pair in sorted(truth - original):
        excerpt = original_quotes.get(pair)
        explanation = (
            "Pair was outside the worker review window." if excerpt is None else
            "Worker-selected excerpt did not produce a discrepancy signal."
        )
        explained.append(dict(
            paths=list(pair), explanation=explanation,
            original_signals=signals(excerpt["left"]["quote"], excerpt["right"]["quote"]) if excerpt else [],
            deep_signals=predicted.get(pair, []),
        ))
    return dict(
        document_pairs=len(quotes) * (len(quotes) - 1) // 2, fragment_pairs=examined,
        predicted=len(candidates), expected=len(truth), true_positive=tp, false_positive=fp,
        false_negative=fn, precision=_ratio(tp, tp + fp), recall=_ratio(tp, tp + fn),
        missed=[list(pair) for pair in sorted(truth - candidates)],
        false_alarms=[list(pair) for pair in sorted(candidates - truth)],
        initial_misses=explained,
    )


def run_audit(root: Path) -> dict:
    vault, state = root / "vault", root / "index"
    vault.mkdir(parents=True)
    state.mkdir(parents=True)
    truth, texts, reviews = _populate(vault)

    retrieval = VaultRetrieval(vault)
    hits = total = reciprocal = exact = checked = fabricated_rejected = 0
    probes = []
    for name, *_ in _CASES:
        expected = {_path(name, "a"), _path(name, "b")}
        context = retrieval.search(_QUESTIONS[name])
        pages = context["retrieved_pages"]
        ranks = [rank for rank, page in enumerate(pages, 1) if page["path"] in expected]
        hits += len(ranks)
        total += len(expected)
        reciprocal += 1 / min(ranks) if ranks else 0
        probes.append(dict(query=_QUESTIONS[name], ranks=ranks, expected=2))
        for page in pages:
            for quote in page["quotes"]:
                checked += 1
                result = resolve_citation(SimpleNamespace(ref=quote["id"]), context)
                exact += bool(result and result[1] in texts[result[0]["path"]])
        fabricated_rejected += resolve_citation(SimpleNamespace(ref="invented-source"), context) is None

    for _ in range(len(texts) + 1):
        index = worker_analysis.process(vault, state)
        if not index["pending"]:
            break
    else:
        raise RuntimeError("index did not converge")
    shortlisted = worker_analysis.shortlist(vault, state, 100)
    predicted = {tuple(sorted((item["left"]["path"], item["right"]["path"])))
                 for item in shortlisted["candidates"]}
    tp, fp, fn = len(predicted & truth), len(predicted - truth), len(truth - predicted)

    # Read a real indexed pair and invalidate its evidence after a source edit.
    changed = _path("atlas", "a")
    before = worker_analysis.review(vault, state, 100, context=True)
    deeper = _deep_candidates(vault, texts, truth, predicted, before)
    (vault / changed).write_text(texts[changed] + "\nУточнение версии.\n", encoding="utf-8")
    after = worker_analysis.review(vault, state, 100)
    def includes(report):
        return any(changed in (pair["left"]["path"], pair["right"]["path"])
                   for pair in report["candidates"])

    # Exercise production post-classification rules on explicitly labelled
    # assessments; no semantic model is simulated or scored here.
    decisions = []
    for assessment, expected in reviews:
        status, reason = review_rules.classify(assessment, texts)
        decisions.append((assessment, status, reason, expected))
    with sqlite3.connect(state / "review.sqlite") as db:
        rows = [(assessment, status, reason) for assessment, status, reason, _ in decisions]
        first = review_store.sync(db, rows)
        identity = first[0]["id"]
        review_store.decide(db, identity, "resolved", "Synthetic manual decision")
        second = review_store.sync(db, rows)

    return dict(
        documents=len(texts),
        retrieval=dict(probes=len(probes), relevant_retrieved=hits, relevant_expected=total,
                       recall_at_8=_ratio(hits, total), mean_reciprocal_rank=_ratio(reciprocal, len(probes)),
                       details=probes),
        citations=dict(checked=checked, exact=exact, fabricated_rejected=fabricated_rejected,
                       fabricated_probes=len(probes)),
        conflicts=dict(expected=len(truth), predicted=len(predicted), true_positive=tp,
                       false_positive=fp, false_negative=fn, precision=_ratio(tp, tp + fp),
                       recall=_ratio(tp, tp + fn), truncated=shortlisted["truncated"],
                       missed=[list(pair) for pair in sorted(truth - predicted)],
                       false_alarms=[list(pair) for pair in sorted(predicted - truth)]),
        deeper_conflicts=deeper,
        stale=dict(before=includes(before), excluded_after_change=includes(before) and not includes(after)),
        review=dict(probes=len(decisions), correct=sum(status == expected for _, status, _, expected in decisions),
                    manual_survives_sync=second[0]["status"] == "resolved"),
        metric_definitions={
            "recall_at_8": "Expected relevant notes retrieved among the application's first eight results / expected relevant notes.",
            "mean_reciprocal_rank": "Mean inverse rank of the first relevant note, zero when absent.",
            "citation_exact": "Retrieved quote refs resolved by the application and found verbatim in synthetic source text.",
            "conflicts": "Document-pair shortlist against five human-authored conflict labels; false positives are shortlisted non-conflict pairs, false negatives are missed labelled pairs. No LLM.",
            "deeper_conflicts": "Exhaustive fragment-pair screening across the same synthetic documents using production fragments and discrepancy signals. Same five document-pair conflict labels; no LLM or ranking limit.",
            "review": "Local post-classification rules applied to human-labelled assessments; validates decision handling, not semantic classification accuracy.",
            "stale": "A previously indexed document is excluded after its bytes change before reindexing.",
        },
    )
