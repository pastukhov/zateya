"""Local wiki upkeep. The gateway is the only writer of managed sections."""
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from itertools import combinations
import json
import os
from pathlib import Path
import re
import time
from urllib.parse import quote
import uuid

import yaml

from .atlas import ATLAS, START, END, render
from .topic_pages import updates
from .eligibility import ai_excluded
from .review_page import PAGE, _text
from .quality import noise
from .store import KnowledgeConflict, digest

TOPIC = '<!-- site-private:start -->\n<!-- zateya:topic:start -->'
NIGHT = '<!-- zateya:night:start -->'
ENDS = {START: END, TOPIC: '<!-- zateya:topic:end -->\n<!-- site-private:end -->',
        NIGHT: '<!-- zateya:night:end -->'}
DEVICE = 'system:wiki-care'
LOCAL = timezone(timedelta(hours=3))


def due(meta):
    for key in ('review_after', 'verified', 'updated'):
        if meta.get(key):
            try:
                value = date.fromisoformat(str(meta[key])[:10])
                return value if key == 'review_after' else value + timedelta(days=180)
            except (ValueError, OverflowError):
                return None


def topic_block(lines):
    return '\n'.join([TOPIC, '## Последние связанные идеи', '', *lines, ENDS[TOPIC]])


def _section(text, start):
    end = ENDS[start]
    if start not in text and end not in text:
        return ''
    if text.count(start) != 1 or text.count(end) != 1 or text.index(start) >= text.index(end):
        raise KnowledgeConflict('invalid managed markers')
    return text[text.index(start):text.index(end)+len(end)]


def _replace(path, raw, start, block, previous):
    text = raw.decode() if raw is not None else ''
    old = _section(text, start)
    if old != _section(previous.get(path, ''), start):
        raise KnowledgeConflict('managed wiki section edited')
    if old == block:
        return None
    if old:
        after = text.replace(old, block, 1)
    else:
        prefix = text if raw is not None else '---\nprivate: true\npublish: false\n---\n\n# Актуальные вопросы'
        if start == START:
            prefix = '---\nprivate: true\npublish: false\nai_review: false\n---\n\n# Карта знаний'
        after = prefix + '\n\n' + block + '\n'
    return dict(path=path, before=text if raw is not None else None, after=after)


def parse_note(path, raw):
    from .live_compare import _clean
    from .retrieval import terms
    text = raw.decode()
    if ai_excluded(text):
        return None
    meta = {}
    if text.startswith('---\n') and '\n---\n' in text[:8192]:
        header = text[4:].split('\n---\n', 1)[0]
        header = header.replace('<!-- site-private:start -->','').replace('<!-- site-private:end -->','')
        meta = yaml.safe_load(header) or {}
    if not isinstance(meta, dict):
        return None
    title = str(meta.get('title') or Path(path).stem)[:100]
    body = _clean(path, text)
    prose = [line.strip() for line in body.splitlines() if line.strip()
             and not line.startswith(('#','>','[[')) and '[[' not in line and '://' not in line]
    plain = ' '.join(' '.join(prose).casefold().split())
    return dict(raw=raw, meta=meta, title=title, plain=plain, plain_raw=" ".join(prose),
                       preview=prose[0][:140] if prose else '',
                       words=set(terms(title + ' ' + plain)) - {'зате', 'провер', 'иде'})


def _load(store):
    notes = {}
    total = 0
    for folder in ('ideas', 'wiki/concepts', 'Материалы'):
        for file in sorted(store._path(folder).glob('*.md')):
            if file.name.startswith('.'):
                continue
            path = file.relative_to(store.root).as_posix()
            info = store._path(path).stat()
            if not file.is_file() or info.st_nlink != 1 or info.st_size > 524288:
                raise KnowledgeConflict('unsafe wiki input')
            raw = store._read(path)
            total += len(raw)
            if total > 16000000 or len(notes) >= 500:
                raise KnowledgeConflict('wiki scan incomplete')
            note = parse_note(path, raw)
            if note is not None:
                notes[path] = note
    return notes


def _link(path, note, parent=PAGE):
    target = os.path.relpath(path, Path(parent).parent)
    return '[' + _text(note['title']) + '](' + quote(target, safe='/') + ')'


def _targets(meta, topics):
    refs = []
    for key in ('topics', 'category', 'concepts'):
        value = meta.get(key, [])
        refs.extend(value if isinstance(value, list) else [value])
    for ref in refs:
        if not isinstance(ref, str):
            continue
        name = ref.removeprefix('[[').removesuffix(']]').split('|')[0].split('#')[0]
        path = name.removeprefix('Затея/').removesuffix('.md') + '.md'
        if path in topics:
            yield path


def _summary(notes, ideas, topics, members, today):
    groups = defaultdict(list)
    dates = []
    missing = []
    for path, note in notes.items():
        when = due(note['meta'])
        if when and when <= today:
            dates.append((when, path))
        elif not when:
            missing.append(path)
    for when, path in sorted(dates):
        groups['Пора перепроверить'].append(f'{when} — ' + _link(path, notes[path]))
    for path in missing:
        groups['Нет даты проверки'].append(_link(path, notes[path]))
    ideas = {p for p in ideas if not noise(notes[p])}
    for left, right in combinations(sorted(ideas), 2):
        a, b = notes[left], notes[right]
        common = a['words'] & b['words']
        if a['plain'] and a['plain'] == b['plain']:
            label = 'Совпадающие тексты'
        elif len(common) >= 5 and len(common) / len(a['words'] | b['words']) >= .55:
            label = 'Возможно, одна идея'
        else:
            continue
        groups[label].append(_link(left, a) + ' · ' + _link(right, b))
    for path in sorted(ideas):
        for topic in sorted(topics):
            if path in members[topic] or Path(topic).stem.encode() in notes[path]['raw']:
                continue
            words = notes[path]['words']
            common = words & notes[topic]['words']
            if len(common) >= 5 and len(common) / len(words) >= .45:
                groups['Возможные связи'].append(_link(path, notes[path]) + ' → ' + _link(topic, notes[topic]))
    lines = [NIGHT, '## Проверка базы знаний', '[[Затея/Обзор/Карта знаний]]', '', f'Сводка за {today}. Срок проверки не означает, что сведения неверны.']
    if not groups:
        lines.extend(['', 'Дополнительных вопросов нет.'])
    for title, items in groups.items():
        lines.extend(['', f'### {title} ({len(items)})', ''])
        lines.extend('- ' + item for item in items[:5])
    lines.extend(['', 'Все сроки — [[Затея/Обзор/Актуальность.base|Актуальность]].', ENDS[NIGHT]])
    return '\n'.join(lines)


def maintain(store, today, *, nightly=True, pairs=(), decisions=(), spans=None, reports=None):
    with store._locked() as db:
        store._recover(db)
        previous = {}
        for payload, in db.execute("SELECT payload FROM commits WHERE device=? AND status='done' ORDER BY rowid DESC", (DEVICE,)):
            for change in json.loads(payload):
                if change['path'].endswith(('.md', '.canvas')):
                    previous.setdefault(change['path'], change['after'])
        notes = _load(store)
        topics = {p for p in notes if p.startswith('wiki/concepts/')}
        ideas = {p for p in notes if p.startswith('ideas/')}
        members = defaultdict(list)
        for path in sorted(ideas):
            for topic in set(_targets(notes[path]['meta'], topics)):
                members[topic].append(path)
        changes = []
        for path in sorted(topics):
            raw = notes[path]['raw']
            if not members[path] and path not in previous:
                continue
            lines = []
            recent = sorted(members[path], key=lambda p: str(notes[p]['meta'].get('updated') or
                            notes[p]['meta'].get('created') or ''), reverse=True)
            for item in recent[:8]:
                preview = notes[item]['preview']
                lines.append('- ' + _link(item, notes[item], path) + (' — ' + _text(preview) if preview else ''))
            block = topic_block(lines or ['Связанных идей пока нет.'])
            changes.append(_replace(path, raw, TOPIC, block, previous))
        changed = sum(bool(c) for c in changes)
        existing = store._read(ATLAS)
        if existing is None or ATLAS in previous:
            pages, index = updates(store, previous, notes, pairs, spans or {}, decisions, reports or {}, today)
            changes.extend(pages)
            changes.append(_replace(ATLAS, existing, START, render(notes, today, pairs, decisions, index), previous))
        if nightly:
            block = _summary(notes, ideas, topics, members, today)
            changes.append(_replace(PAGE, store._read(PAGE), NIGHT, block, previous))
        changes = [c for c in changes if c]
        if changes:
            publish_locked(store, db, changes, DEVICE)
        return dict(topics=changed, written=bool(changes), ideas=len(ideas))


def scheduled(store, now=None):
    today = ((now or datetime.now(LOCAL)) - timedelta(hours=3)).date()
    from .review_exchange import _root, Exchange
    neighbors = _root() / 'neighbors.json'
    ready = neighbors.is_file()
    marker = store.state / 'atlas-night'
    payload = neighbors.read_bytes() if ready else b'[]'
    decisions = Exchange().rows() if Exchange.available() else []
    stamp = str(today)
    nightly = not marker.exists() or marker.read_text() != stamp
    pairs = json.loads(payload)
    offsets = _root() / "topic-spans.json"
    spans = json.loads(offsets.read_bytes()) if offsets.is_file() else {}
    briefs = _root() / "briefs.json"
    reports = json.loads(briefs.read_bytes()) if briefs.is_file() else {}
    result = maintain(store, today, nightly=nightly, pairs=pairs, decisions=decisions, spans=spans, reports=reports)
    if nightly:
        marker.write_text(stamp)
    return result


def publish_locked(store, db, changes, device):
    publication = uuid.uuid4().hex
    task = dict(id=publication, created_ns=time.time_ns(),
                files={'Затея/'+c['path']: digest(c['after'].encode()) for c in changes})
    changes.append(dict(path=f'.sync/{publication}.json', before=None, after=json.dumps(task)))
    db.execute("INSERT INTO commits VALUES (?, ?, NULL, 'pending', ?, ?)",
               (publication, device, json.dumps(changes, ensure_ascii=False), '{}'))
    store._apply(changes)
    db.execute("UPDATE commits SET status='done' WHERE id=?", (publication,))
