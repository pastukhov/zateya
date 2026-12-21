"""Deterministic, bounded lexical candidate groups for cross-document claims."""
from collections import defaultdict
from itertools import combinations

from .retrieval import terms


MAX_GROUP = 32
OVERLAP = 8
CONTENT_WORDS = 6
COMMON = frozenset(
    'the and for with from this that are was has have not will can may '
    'был быть есть факт данн информац указан содерж текст документ свед '
    'также являет составл может должн'.split()
)


def _normalized(text):
    return tuple(sorted(set(terms(text))))


def groups(records):
    """Return candidate sets of original record indices, each spanning documents."""
    entities = [_normalized(record['entity']) for record in records]
    topics = [_normalized(record['topic']) for record in records]
    content = [
        set(terms(record['claim'] + ' ' + record['quote'])) - COMMON
        for record in records
    ]
    paths = [record['path'] for record in records]
    buckets = defaultdict(list)
    postings = defaultdict(list)
    selected = set()

    for index, words in enumerate(content):
        for word in words:
            if len(word) >= 3 and not word.isdecimal():
                postings[word].append(index)
        if entities[index]:
            buckets['entity', entities[index]].append(index)
        if topics[index]:
            buckets['topic', topics[index]].append(index)

    def stable(index):
        record = records[index]
        return (paths[index], record['entity'], record['topic'],
                record['claim'], record['quote'], index)

    def add(indices, key):
        if len(indices) < 2 or len({paths[index] for index in indices}) < 2:
            return
        ordered = sorted(indices, key=key)
        first = ordered[0]
        alternative = next(index for index in ordered if paths[index] != paths[first])
        for start in range(0, len(ordered), MAX_GROUP - OVERLAP):
            window = ordered[start:start + MAX_GROUP]
            if len({paths[index] for index in window}) == 1:
                anchor = alternative if paths[window[0]] == paths[first] else first
                window = window[:MAX_GROUP - 1] + [anchor]
            selected.add(tuple(sorted(window)))
            if start + MAX_GROUP >= len(ordered):
                break

    for (kind, _), indices in sorted(buckets.items()):
        secondary = topics if kind == 'entity' else entities
        add(indices, lambda index: (secondary[index], stable(index)))

    # Shared pairs of relatively uncommon lexical terms bridge inconsistent
    # entity and topic labels. Limit the number of indexed terms per claim,
    # then select its most specific multi-document bucket.
    pairs = defaultdict(list)
    for index, words in enumerate(content):
        eligible = [
            word for word in words
            if len(word) >= 3 and not word.isdecimal() and len(postings[word]) > 1
        ]
        rare = sorted(eligible, key=lambda word: (len(postings[word]), word))
        for pair in combinations(sorted(rare[:CONTENT_WORDS]), 2):
            pairs[pair].append(index)

    candidates = defaultdict(list)
    for pair, indices in pairs.items():
        if len({paths[index] for index in indices}) > 1:
            for index in indices:
                candidates[index].append(pair)

    chosen = {
        min(options, key=lambda pair: (len(pairs[pair]), pair))
        for options in candidates.values()
    }
    for pair in sorted(chosen):
        add(pairs[pair], lambda index: (entities[index], topics[index], stable(index)))

    # Prefer maximal windows when independent keys produce nested results.
    # An inverted index avoids comparing every pair of groups.
    maximal = []
    containing = defaultdict(list)
    for candidate in sorted(selected, key=lambda indices: (-len(indices), indices)):
        prior = min((containing[index] for index in candidate), key=len)
        if any(previous.issuperset(candidate) for previous in prior):
            continue
        previous = frozenset(candidate)
        maximal.append(list(candidate))
        for index in candidate:
            containing[index].append(previous)
    return sorted(maximal)
