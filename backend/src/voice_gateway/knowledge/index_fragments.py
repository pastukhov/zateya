"""Extract local, literal Markdown fragments for the knowledge index."""

from datetime import date
import re
from urllib.parse import unquote

from .audit import _relative_parts


_MAX_QUOTE = 1200
_MAX_CONTEXT = 350
_LABEL = re.compile(
    r'(?<!\w)(?:\*\*|__)?'
    r'(?P<label>предпосылка|предпосылки|условие|условия|premise|condition|'
    r'проверено|verified(?:[ \t]+on)?)'
    r'(?:\*\*|__)?[ \t]*:[ \t]*(?:\*\*|__)?[ \t]*',
    re.IGNORECASE,
)
_DATE = re.compile(r'[0-9]{4}-[0-9]{2}-[0-9]{2}(?=$|[ \t.,;!?)\]])')
_LINK = re.compile(
    r'(?<!\[)\[\[(?P<wiki>[^\[\]\r\n]+)\]\](?!\])'
    r'|(?<!\[)\[[^\[\]\r\n]*\]\((?P<markdown>[^()\[\]\r\n]+)\)'
)
_BAD_ESCAPE = re.compile(r'%(?![0-9a-fA-F]{2})')


def _paragraphs(content):
    """Yield source ranges for consecutive nonblank lines."""
    start = None
    end = offset = 0
    for line in content.splitlines(keepends=True):
        if line.strip():
            if start is None:
                start = offset
            end = offset + len(line.rstrip('\r\n'))
        elif start is not None:
            yield start, end
            start = None
        offset += len(line)
    if start is not None:
        yield start, end


def _metadata(paragraph):
    premises = []
    verified_dates = set()
    for line in paragraph.splitlines():
        labels = list(_LABEL.finditer(line))
        for index, match in enumerate(labels):
            end = labels[index + 1].start() if index + 1 < len(labels) else len(line)
            value = line[match.end():end].strip()
            label = match['label'].casefold()
            if label == 'проверено' or label.startswith('verified'):
                found = _DATE.match(value)
                if found is not None:
                    try:
                        verified_dates.add(date.fromisoformat(found[0]).isoformat())
                    except ValueError:
                        pass
            elif value:
                premises.append(value)
    premise = '\n'.join(premises)
    # Do not duplicate an arbitrarily large field in every piece of its paragraph.
    # The complete field is still retained in the literal quotes.
    return (premise if 0 < len(premise) <= _MAX_QUOTE else None,
            next(iter(verified_dates)) if len(verified_dates) == 1 else None)


def _local_link(match):
    if match['wiki'] is not None:
        target = match['wiki'].split('|', 1)[0].strip()
    else:
        markdown = match['markdown'].strip()
        if markdown.startswith('<'):
            target, closing, title = markdown[1:].partition('>')
            if not closing or '<' in target:
                return None
        else:
            target, quote, remainder = markdown.partition('"')
            title = quote + remainder
        if title:
            if markdown.startswith('<'):
                if not title[0].isspace():
                    return None
            elif not target[-1:].isspace():
                return None
            title = title.strip()
            if len(title) < 2 or not (title.startswith('"') and title.endswith('"')) or '"' in title[1:-1]:
                return None
        if '<' in target or '>' in target or '"' in target or _BAD_ESCAPE.search(target):
            return None
    target = target.split('#', 1)[0].strip()
    try:
        # A link is data only. Do not resolve it against the filesystem.
        target = unquote(target, errors='strict')
        if ':' in target or '?' in target or any(ord(char) < 32 or ord(char) == 127 for char in target):
            return None
        _relative_parts(target)
    except (ValueError, UnicodeError):
        return None
    return target


def fragments(content: str):
    """Yield numbered literal paragraph excerpts with bounded source context.

    Long paragraphs keep their paragraph number; their pieces are contiguous
    and disjoint. A local link belongs to the piece where its markup begins.
    Explicit metadata applies to the whole paragraph.
    """
    for paragraph, (start, end) in enumerate(_paragraphs(content), 1):
        source = content[start:end]
        premise, verified_on = _metadata(source)
        matches = iter(_LINK.finditer(source))
        link = next(matches, None)
        left = start
        while left < end:
            right = min(left + _MAX_QUOTE, end)
            # Do not divide a CRLF between pieces.
            if content[right - 1:right + 1] == '\r\n':
                right -= 1
            targets = {}
            while link is not None and link.start() < right - start:
                target = _local_link(link)
                if target is not None:
                    targets[target] = None
                link = next(matches, None)
            yield dict(paragraph=paragraph, quote=content[left:right],
                       before=content[max(0, left - _MAX_CONTEXT):left],
                       after=content[right:right + _MAX_CONTEXT],
                       premise=premise, verified_on=verified_on, links=list(targets))
            left = right
