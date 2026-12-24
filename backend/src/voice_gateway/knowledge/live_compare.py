"""Incremental comparisons against current, previously extracted claims."""

from collections import defaultdict
import hashlib
import os
import re
from types import SimpleNamespace

from . import claims
from .audit import _metadata
from .claim_groups import COMMON
from .full_audit import _chunks, _PRIVATE, _SECRET
from .retrieval import canonical_link, terms
from .review_rules import classify


_SERVICE_FIELD = re.compile(
    r'^\s*(?:>\s*)?(?:[-*]\s*)?\**(?:status|checked_at|Первичные проверки)\**\s*:',
    re.I,
)
_FENCE = re.compile(r'^\s*(?:`{3,}|~{3,})')
_GENERATED_LINKS = re.compile(r'<!-- site-private:start -->\s*(?:> \[!info\]- Связи Затеи|<!-- zateya:topic:start -->).*?(?:<!-- site-private:end -->|\Z)', re.S)
_COMMENT = re.compile(r'<!--.*?(?:-->|\Z)|%%.*?(?:%%|\Z)', re.S)


def _clean(path, text):
    _, _, body = _metadata(path, text)
    body = _COMMENT.sub('\n', _PRIVATE.sub('\n', _GENERATED_LINKS.sub('\n', body)))
    lines = []
    fenced = service = False
    for line in body.splitlines():
        if _FENCE.match(line):
            fenced = not fenced
            continue
        if fenced:
            continue
        if line.strip().lower().startswith('> [!site-check]'):
            service = True
        if service and not line.lstrip().startswith('>'):
            service = False
        if service or _SERVICE_FIELD.match(line) or _SECRET.search(line):
            continue
        lines.append(line)
    return '\n'.join(lines)


def _digest(text):
    return hashlib.sha256(text.encode('utf-8')).hexdigest()


def _labels(record):
    return [frozenset(terms(record[key])) for key in ('entity', 'topic')]


def _words(record):
    return {word for word in terms(record['claim'] + ' ' + record['quote'])
            if len(word) >= 3 and not word.isdecimal()} - COMMON


def _context(record, content):
    lines = content.splitlines()
    heading = ''
    neighbors = []
    for i, line in enumerate(lines):
        if line.lstrip().startswith('#'):
            heading = line
        if record['quote'] in line:
            neighbors = lines[max(0, i - 2):i + 3]
            break
    return {
        'quote': record['quote'],
        'heading': heading[:400],
        'surrounding': '\n'.join(neighbors)[:1800],
    }


def _compare(client, block):
    """Select only pairs between the new claim at index zero and old claims."""
    schema = claims._object({'pairs': claims._array(claims._object({
        'left': {'type': 'integer', 'enum': [0]},
        'right': {'type': 'integer', 'enum': list(range(1, len(block)))},
    }))})

    def validate(result):
        claims._fields(result, schema)
        if not isinstance(result['pairs'], list):
            raise ValueError('Invalid candidate pairs')
        for pair in result['pairs']:
            claims._fields(pair, schema['properties']['pairs']['items'])
            claims._index(pair['left'], len(block))
            claims._index(pair['right'], len(block))
            if pair['left'] != 0 or pair['right'] == 0:
                raise ValueError('Candidate must involve the new claim')

    result = client.call(
        'live_compare', claims._MINI, claims._UNTRUSTED +
        'Find potentially incompatible or superseding claims involving only the '
        'new source claim at index zero. Compare it to each old claim using the '
        'literal evidence; skip unrelated claims and compatible restatements. '
        'Include ambiguous dates or conditions for later verification. Return '
        'only pairs with left equal to zero and right equal to an old claim index.',
        {'claims': [dict({key: record[key] for key in ('quote', 'entity', 'topic', 'claim')},
                         index=i) for i, record in enumerate(block)]},
        schema, validate,
    )
    return sorted({pair['right'] for pair in result['pairs']})


def _confirm(client, left, right, clean):
    def validate(result):
        claims._fields(result, claims._CONFIRM_SCHEMA)
        if result['classification'] not in claims._CLASSES:
            raise ValueError('Invalid classification')
        claims._string(result['reason'])

    return client.call(
        'live_confirm', claims._FULL, claims._UNTRUSTED +
        'Compare the two literal quotes using nearby document text and headings only '
        'to establish their context, dates, alternatives and decisions. Classify as '
        'conflict only for incompatible claims about the same entity, conditions and '
        'time. An explicit superseding decision or chronological change is changed; '
        'different scope, dates, conditions or tentative itinerary alternatives are '
        'context; insufficient evidence is uncertain; compatible claims are consistent. '
        'Explain briefly in Russian. Do not select or invent any other evidence.',
        {side: _context(record, clean[record['path']])
         for side, record in (('left', left), ('right', right))},
        claims._CONFIRM_SCHEMA, validate,
    )


def compare_new(client, path, text, prior, texts):
    """Return new claims and confirmed conflicts involving the new document only.

    Texts must be the current raw UTF-8 Markdown snapshots, preserving line endings.
    """
    clean = {path: _clean(path, text)}
    sha = _digest(text)
    vault = os.environ.get('ZATEYA_INDEX_NAME', 'obsidian')
    records = []
    for _, phrases in _chunks({path: SimpleNamespace(content=clean[path])}, {'excluded': 0}):
        for result in claims.extract(client, phrases):
            record = dict(path=path, sha256=sha, link=canonical_link(vault, path),
                          quote=phrases[result['index']], entity=result['entity'],
                          topic=result['topic'], claim=result['claim'])
            if not any(_SECRET.search(record[key]) for key in ('entity', 'topic', 'claim')):
                records.append(record)

    by_label = defaultdict(set)
    by_word = defaultdict(set)
    old = []
    digests = {}
    for record in prior:
        source = record['path']
        if source == path or source not in texts:
            continue
        if source not in digests:
            digests[source] = _digest(texts[source])
        if record['sha256'] != digests[source]:
            continue
        if source not in clean:
            clean[source] = _clean(source, texts[source])
        if not record['quote'] or record['quote'] not in clean[source]:
            continue
        if any(_SECRET.search(record[key]) for key in ('quote', 'entity', 'topic', 'claim')):
            continue
        index = len(old)
        old.append(record)
        for kind, label in enumerate(_labels(record)):
            if label:
                by_label[kind, label].add(index)
        for word in _words(record):
            by_word[word].add(index)

    assessments = []
    seen = set()
    current_texts = dict(texts, **{path: text})
    for record in records:
        entity, topic = _labels(record)
        indices = set(by_label[0, entity])
        overlap = defaultdict(int)
        for word in _words(record):
            for index in by_word[word]:
                overlap[index] += 1
        indices.update(index for index in by_label[1, topic] if overlap[index] >= 1)
        indices.update(index for index, count in overlap.items() if count >= 2)
        related = sorted(index for index in indices if old[index]['quote'] != record['quote'])
        for offset in range(0, len(related), 31):
            block = [record] + [old[index] for index in related[offset:offset + 31]]
            for index in _compare(client, block):
                left, right = block[0], block[index]
                identity = (left['quote'], right['path'], right['quote'])
                if identity in seen:
                    continue
                seen.add(identity)
                assessment = dict(_confirm(client, left, right, clean), citations=[left, right])
                if assessment['classification'] == 'conflict' and classify(assessment, current_texts)[0] == 'open':
                    assessments.append(assessment)
    return records, assessments
