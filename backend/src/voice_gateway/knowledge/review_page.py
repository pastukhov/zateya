"""Publish the managed review block through the knowledge writer's journal."""
from __future__ import annotations

import json
import re
import time
import uuid
from pathlib import PurePosixPath
from urllib.parse import quote

from .store import KnowledgeConflict, KnowledgeStore, digest


PAGE = 'Обзор/Актуальные вопросы.md'
BEGIN = '<!-- zateya:review:start -->'
END = '<!-- zateya:review:end -->'
DEVICE = 'system:knowledge-review-page'
EMPTY = 'Открытых вопросов нет.'
LABELS = {
    'resolved': 'Решено',
    'alternative': 'Допустимая альтернатива',
    'false_positive': 'Ложное срабатывание',
    'obsolete': 'Устарело',
}


def _text(value):
    # Prevent headings, raw HTML, links, embeds and multiline list injection.
    value = ' '.join(value.split())
    return re.sub(r'([!"#$%&\x27()*+,./:;<=>?@\[\]\\^_`{|}~-])', r'\\\1', value)


def _citation(item):
    path = item['path']
    parts = PurePosixPath(path).parts
    if len(parts) < 3 or parts[0] != 'Затея' or parts[1] not in ('ideas', 'wiki', 'builds') or '..' in parts:
        raise ValueError('invalid review citation')
    if not path.endswith('.md'):
        raise ValueError('invalid review citation')
    target = '../' + quote('/'.join(parts[1:]), safe='/')
    return f'  - [{_text(parts[-1][:-3])}]({target}) — {_text(item["quote"])}'


def _render(rows):
    opened = sorted((row for row in rows if row['status'] == 'open'), key=lambda row: row['id'])
    closed = sorted((row for row in rows if row['status'] != 'open'),
                    key=lambda row: (row['decided_at'], row['id']), reverse=True)
    lines = [BEGIN, '## Открытые вопросы', '']
    if not opened:
        lines.append(EMPTY)
    for row in opened:
        lines.append('- ' + _text(row['question']))
        lines.extend(_citation(item) for item in row['citations'])
    if closed:
        lines.extend(['', '## История решений', ''])
        for row in closed:
            lines.append(f'- **{LABELS[row["status"]]}** — {_text(row["decided_at"])} — {_text(row["question"])}')
            if row.get('reason'):
                lines.append('  - Ответ — ' + _text(row['reason']))
            lines.extend(_citation(item) for item in row['citations'])
    lines.extend(['', END])
    return '\n'.join(lines)


def _section(text):
    if BEGIN not in text and END not in text:
        return None
    if text.count(BEGIN) != 1 or text.count(END) != 1:
        raise KnowledgeConflict('invalid review section')
    start = text.index(BEGIN)
    end = text.index(END) + len(END)
    if start >= end or (start and text[start - 1] != '\n') or (end < len(text) and text[end] != '\n'):
        raise KnowledgeConflict('invalid review section')
    return start, end


def publish_page(store: KnowledgeStore, rows: list[dict]) -> bool:
    """Return whether a new publication was queued (including page creation)."""
    with store._locked() as db:
        store._recover(db)
        previous = db.execute(
            "SELECT status, payload FROM commits WHERE device=? ORDER BY rowid DESC LIMIT 1",
            (DEVICE,),
        ).fetchone()
        before = store._read(PAGE)
        text = before.decode() if before is not None else ''
        section = _section(text)

        if previous is not None:
            if previous['status'] != 'done' or section is None:
                raise KnowledgeConflict('review publication changed or interrupted')
            published = json.loads(previous['payload'])[0]['after']
            old_section = _section(published)
            if text[slice(*section)] != published[slice(*old_section)]:
                raise KnowledgeConflict('managed review section changed')
        elif section is not None:
            # There is no trustworthy before-image for a pre-existing managed block.
            raise KnowledgeConflict('unrecognized managed review section')
        elif not rows:
            return False

        block = _render(rows)
        if section:
            start, end = section
            after = text[:start] + block + text[end:]
        elif before is None:
            after = '---\nprivate: true\npublish: false\n---\n\n# Актуальные вопросы\n\n' + block + '\n'
        elif len(re.findall(r'(?m)^' + re.escape(EMPTY) + '$', text)) == 1:
            after = re.sub(r'(?m)^' + re.escape(EMPTY) + '$', lambda _: block, text, count=1)
        else:
            separator = '\n\n' if not text.endswith('\n') else '\n'
            after = text + separator + block + '\n'

        if after == text:
            return False
        publication = uuid.uuid4().hex
        changes = [
            {'path': PAGE, 'before': before.decode() if before is not None else None, 'after': after},
            {'path': f'.sync/{publication}.json', 'before': None, 'after': json.dumps({
                'id': publication,
                'created_ns': time.time_ns(),
                'files': {'Затея/' + PAGE: digest(after.encode())},
            }, ensure_ascii=False)},
        ]
        db.execute("INSERT INTO commits VALUES (?, ?, NULL, 'pending', ?, ?)",
                   (publication, DEVICE, json.dumps(changes, ensure_ascii=False), '{}'))
        store._apply(changes)
        db.execute("UPDATE commits SET status='done' WHERE id=?", (publication,))
        return True


def publish_current(store):
    from .review_exchange import Exchange
    from .review_voice import current

    rows = [r for r in Exchange().rows() if r['status'] != 'open' or current(store.vault, r)]
    return publish_page(store, rows)


async def run_publisher(store):
    import asyncio
    import logging

    from .maintenance import scheduled
    next_scan = 0
    while True:
        try:
            await asyncio.to_thread(publish_current, store)
        except Exception as exc:
            logging.getLogger(__name__).warning('Review page deferred (%s)', type(exc).__name__)
        if time.monotonic() >= next_scan:
            try:
                result = await asyncio.to_thread(scheduled, store)
                if result['written']:
                    logging.getLogger(__name__).info("Updated wiki topics: %d", result['topics'])
            except Exception as exc:
                logging.getLogger(__name__).warning("Wiki maintenance deferred (%s)", type(exc).__name__)
            next_scan = time.monotonic() + 180
        await asyncio.sleep(20)
