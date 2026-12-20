"""Read-only, bounded selection of Markdown pairs for a knowledge audit.

Candidates are lexical matches. Deciding whether two claims conflict is a
separate operation.
"""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from contextlib import contextmanager
from dataclasses import dataclass
import hashlib
from itertools import combinations
import json
import os
from pathlib import Path
import re
import stat
import sys
import unicodedata
from urllib.parse import unquote

import yaml

from .retrieval import EXCLUDED, canonical_link, terms


_DIRECTORY_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
_FILE_FLAGS = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
MAX_PAIRS = 100


def _excluded(name):
    return name.startswith('.') or name.casefold() in EXCLUDED


def _relative_parts(path):
    value = os.fspath(path)
    parts = value.rstrip('/').split('/')
    if not value or value.startswith('/') or '\\' in value or any(
        not part or _excluded(part) for part in parts
    ):
        raise ValueError(f'Invalid relative path: {value!r}')
    return tuple(parts)


@contextmanager
def _directory(vault, parts):
    """Open every directory component without following symlinks."""
    root = Path(vault)
    if '..' in root.parts:
        raise ValueError('Vault path must not contain parent traversal')
    root = root.absolute()
    descriptor = os.open('/', _DIRECTORY_FLAGS)
    try:
        for component in (*root.parts[1:], *parts):
            child = os.open(component, _DIRECTORY_FLAGS, dir_fd=descriptor)
            os.close(descriptor)
            descriptor = child
        yield descriptor
    finally:
        os.close(descriptor)


def _identity(info):
    return (
        info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns,
        info.st_nlink,
    )


class _ReadError(Exception):
    def __init__(self, reason, bytes_read=0):
        super().__init__(reason)
        self.bytes_read = bytes_read


def _read_markdown(descriptor, name, cap):
    """Read at most cap bytes and reject a changed or replaced source."""
    before = os.stat(name, dir_fd=descriptor, follow_symlinks=False)
    if not stat.S_ISREG(before.st_mode):
        raise _ReadError('special_file')
    if before.st_nlink != 1:
        raise _ReadError('hardlink')
    if before.st_size > cap:
        raise _ReadError('byte_limit')
    fd = os.open(name, _FILE_FLAGS, dir_fd=descriptor)
    with os.fdopen(fd, 'rb', buffering=0) as stream:
        opened = os.fstat(stream.fileno())
        if _identity(opened) != _identity(before) or not stat.S_ISREG(opened.st_mode):
            raise _ReadError('changed_source')
        try:
            raw = stream.read(before.st_size)
        except OSError as exc:
            # Reserve the attempted read if its partial byte count is unknown.
            raise _ReadError('read_error', before.st_size) from exc
        try:
            after = os.fstat(stream.fileno())
            at_path = os.stat(name, dir_fd=descriptor, follow_symlinks=False)
        except OSError as exc:
            raise _ReadError('changed_source', len(raw)) from exc
        if (
            _identity(before) != _identity(after)
            or _identity(before) != _identity(at_path)
            or len(raw) != before.st_size
        ):
            raise _ReadError('changed_source', len(raw))
    return raw


def _metadata(path, raw_text):
    """Extract optional title and aliases and remove frontmatter from evidence."""
    title = Path(path).stem
    aliases = []
    content = raw_text
    opening = re.match(r'\ufeff?---[ \t]*(?:\r\n|\r|\n|$)', raw_text)
    if opening:
        closing = re.compile(r'(?:(?<=\r)|(?<=\n))---[ \t]*(?:\r\n|\r|\n|$)').search(
            raw_text, opening.end()
        )
        if closing is None:
            raise _ReadError('unclosed_frontmatter')
        if closing.start() - opening.end() <= 8192:
            try:
                # Read only scalar metadata fields from the syntax tree. This
                # avoids constructing timestamps or expanding YAML merge keys.
                meta = yaml.compose(raw_text[opening.end():closing.start()], Loader=yaml.SafeLoader)
                if isinstance(meta, yaml.MappingNode):
                    fields = {
                        key.value: value for key, value in meta.value
                        if isinstance(key, yaml.ScalarNode)
                    }
                    value = fields.get('title')
                    if _string_node(value):
                        title = value.value[:200]
                    values = fields.get('aliases')
                    if _string_node(values):
                        aliases = [values.value[:200]]
                    elif isinstance(values, yaml.SequenceNode):
                        aliases = [item.value[:200] for item in values.value[:20] if _string_node(item)]
            except (yaml.YAMLError, ValueError, OverflowError, RecursionError):
                pass
        content = raw_text[closing.end():]
    else:
        heading = re.search(r'(?m)^# ([^\n]+)', content)
        if heading:
            title = heading[1][:200]
    return title, aliases, content


def _string_node(value):
    if not isinstance(value, yaml.ScalarNode) or value.tag != 'tag:yaml.org,2002:str':
        return False
    try:
        value.value.encode('utf-8')
    except UnicodeEncodeError:
        return False
    return True


def _topic_words(content):
    return {word for word in terms(content) if not word.isdecimal()}


def _normalized_name(name):
    return unicodedata.normalize('NFC', name).casefold()


@dataclass
class _Document:
    path: str
    title: str
    aliases: list[str]
    content: str
    sha256: str
    body: set[str]
    headline: set[str]


def _document(path, raw):
    content = raw.decode('utf-8')
    title, aliases, content = _metadata(path, content)
    if not content.strip():
        raise _ReadError('empty_content')
    return _Document(
        path, title, aliases, content, hashlib.sha256(raw).hexdigest(),
        _topic_words(content),
        _topic_words(' '.join([title, Path(path).stem, *aliases])),
    )


class _Scan:
    def __init__(self, max_files, max_file_bytes, max_total_bytes, max_depth, max_entries):
        self.max_files = max_files
        self.max_file_bytes = max_file_bytes
        self.max_total_bytes = max_total_bytes
        self.max_depth = max_depth
        self.max_entries = max_entries
        self.documents = []
        self.visited_entries = 0
        self.attempted_files = 0
        self.bytes_read = 0
        self.skipped_files = 0
        self.skipped_entries = 0
        self.skip_reasons = Counter()
        self.stopped = False

    def _skip(self, reason, *, file=False):
        self.skip_reasons[reason] += 1
        if file:
            self.skipped_files += 1
        else:
            self.skipped_entries += 1

    def walk(self, descriptor, parts):
        # Bound enumeration itself. If the remaining entries do not fit, we
        # omit this directory instead of taking an arbitrary readdir prefix.
        names = []
        try:
            with os.scandir(descriptor) as entries:
                for entry in entries:
                    if self.visited_entries >= self.max_entries:
                        self._skip('entry_limit')
                        self.stopped = True
                        return
                    self.visited_entries += 1
                    names.append(entry.name)
        except OSError:
            self._skip('read_error')
            return

        for name in sorted(names):
            try:
                info = os.stat(name, dir_fd=descriptor, follow_symlinks=False)
            except OSError:
                self._skip('read_error', file=name.lower().endswith('.md'))
                continue
            is_markdown = name.lower().endswith('.md') and not stat.S_ISDIR(info.st_mode)
            if _excluded(name):
                self._skip('excluded', file=is_markdown)
                continue
            try:
                _relative_parts(name)
                name.encode('utf-8')
            except (ValueError, UnicodeEncodeError):
                self._skip('invalid_path', file=is_markdown)
                continue
            relative = (*parts, name)
            if stat.S_ISDIR(info.st_mode):
                if len(relative) > self.max_depth:
                    self._skip('depth_limit')
                    continue
                try:
                    child = os.open(name, _DIRECTORY_FLAGS, dir_fd=descriptor)
                except OSError:
                    self._skip('read_error')
                    continue
                try:
                    self.walk(child, relative)
                finally:
                    os.close(child)
                if self.stopped:
                    return
            elif not stat.S_ISREG(info.st_mode):
                self._skip('special_file', file=is_markdown)
            elif is_markdown:
                if self.attempted_files >= self.max_files:
                    self._skip('file_limit', file=True)
                    self.stopped = True
                    return
                self.attempted_files += 1
                cap = min(self.max_file_bytes, self.max_total_bytes - self.bytes_read)
                try:
                    raw = _read_markdown(descriptor, name, cap)
                    self.bytes_read += len(raw)
                    self.documents.append(_document('/'.join(relative), raw))
                except _ReadError as exc:
                    self.bytes_read += exc.bytes_read
                    self._skip(str(exc), file=True)
                except (OSError, UnicodeDecodeError):
                    self._skip('read_error', file=True)


def _links(documents):
    by_path = {_normalized_name(doc.path): doc.path for doc in documents}
    by_name = defaultdict(set)
    for doc in documents:
        for name in [Path(doc.path).stem, doc.title, *doc.aliases]:
            by_name[_normalized_name(name)].add(doc.path)

    outgoing = {}
    for doc in documents:
        targets = set()
        wiki = re.findall(r'\[\[([^\[\]\n]+)\]\]', doc.content)
        markdown = re.findall(r'\[[^\[\]\n]+\]\(([^()\n]+)\)', doc.content)
        for link in (*wiki, *markdown):
            target = unquote(link.split('|', 1)[0].split('#', 1)[0]).strip()
            if ':' in target:
                continue
            try:
                _relative_parts(target)
            except ValueError:
                continue
            path = target if target.lower().endswith('.md') else target + '.md'
            candidates = [
                _normalized_name(path),
                _normalized_name((Path(doc.path).parent / path).as_posix()),
            ]
            resolved = next((by_path[key] for key in candidates if key in by_path), None)
            if resolved is None and '/' not in target:
                matches = by_name[_normalized_name(Path(path).stem)]
                if len(matches) == 1:
                    resolved = next(iter(matches))
            if resolved is not None and resolved != doc.path:
                targets.add(resolved)
        outgoing[doc.path] = targets
    return outgoing


def _rank(documents):
    frequency = Counter(word for doc in documents for word in doc.body | doc.headline)
    links = _links(documents)
    ranked = []

    # Fixed-point weights avoid dependence on set iteration or hash seed.
    def weight(words):
        return sum(10000 // frequency[word] + 1 for word in words)

    for left, right in combinations(sorted(documents, key=lambda doc: doc.path), 2):
        body = left.body & right.body
        headline = left.headline & right.headline
        cross = (left.headline & right.body) | (right.headline & left.body)
        direct = right.path in links[left.path] or left.path in links[right.path]
        shared = links[left.path] & links[right.path]
        score = weight(body) + 4 * weight(cross) + 8 * weight(headline)
        score += 100000 * direct + 20000 * len(shared)
        if score:
            ranked.append((-score, left.path, right.path, left, right))
    return sorted(ranked)


def _page(vault, document, other, cap):
    content = document.content
    if len(content) > cap:
        wanted = document.body & (other.body | other.headline)
        starts = range(0, len(content), max(128, cap // 2))
        tail = max(0, len(content) - cap)
        first_text = re.search(r'\S', content).start()

        def window_rank(offset):
            window = content[offset:offset+cap]
            return -bool(window.strip()), -len(wanted & _topic_words(window)), offset

        start = min((*starts, tail, first_text), key=window_rank)
        content = content[start:start+cap]
    return dict(
        path=document.path, title=document.title, sha256=document.sha256,
        link=canonical_link(Path(vault).absolute(), document.path), content=content,
        content_truncated=len(content) < len(document.content),
    )


def audit(
    vault, scope, *, max_files=300, max_file_bytes=131072,
    max_total_bytes=4_000_000, max_depth=16, max_entries=10000,
    max_pairs=20, max_excerpt_chars=1600,
):
    """Return candidate page pairs and coverage, without any writes or network."""
    limits = dict(
        max_files=max_files, max_file_bytes=max_file_bytes,
        max_total_bytes=max_total_bytes, max_depth=max_depth, max_entries=max_entries,
        max_pairs=max_pairs, max_excerpt_chars=max_excerpt_chars,
    )
    if any(type(value) is not int or value <= 0 for value in limits.values()):
        raise ValueError('All audit limits must be positive integers')
    if max_pairs > MAX_PAIRS:
        raise ValueError(f'max_pairs must not exceed {MAX_PAIRS}')
    parts = _relative_parts(scope)
    if len(parts) > max_depth:
        raise ValueError('Scope exceeds depth limit')
    scan = _Scan(max_files, max_file_bytes, max_total_bytes, max_depth, max_entries)
    try:
        with _directory(vault, parts) as descriptor:
            scan.walk(descriptor, parts)
    except OSError as exc:
        raise ValueError('Vault or scope cannot be safely opened') from exc

    ranked = _rank(scan.documents)
    candidates = [
        [_page(vault, left, right, max_excerpt_chars), _page(vault, right, left, max_excerpt_chars)]
        for _, _, _, left, right in ranked[:max_pairs]
    ]
    read_files = len(scan.documents)
    coverage = dict(
        read_files=read_files, scanned_files=scan.attempted_files,
        skipped_files=scan.skipped_files, skipped_entries=scan.skipped_entries,
        visited_entries=scan.visited_entries, bytes_read=scan.bytes_read,
        skip_reasons=dict(scan.skip_reasons),
        possible_pairs=read_files * (read_files - 1) // 2,
        matched_pairs=len(ranked), returned_pairs=len(candidates),
        truncated=bool(scan.skip_reasons) or len(ranked) > len(candidates)
        or any(page['content_truncated'] for pair in candidates for page in pair),
        **limits,
    )
    return {'candidates': candidates, 'coverage': coverage}


def verify_pair_hashes(vault, scope, pair, *, max_file_bytes=131072):
    """Reopen two distinct, scoped Markdown files and compare their raw hashes."""
    try:
        allowed = _relative_parts(scope)
        if (
            len(pair) != 2 or pair[0]['path'] == pair[1]['path']
            or type(max_file_bytes) is not int or max_file_bytes <= 0
        ):
            return False
        for page in pair:
            parts = _relative_parts(page['path'])
            if page['path'] != '/'.join(parts):
                return False
            if len(parts) <= len(allowed) or parts[:len(allowed)] != allowed:
                return False
            if not parts[-1].lower().endswith('.md'):
                return False
            with _directory(vault, parts[:-1]) as descriptor:
                raw = _read_markdown(descriptor, parts[-1], max_file_bytes)
            if hashlib.sha256(raw).hexdigest() != page['sha256']:
                return False
    except (OSError, ValueError, _ReadError, TypeError, KeyError):
        return False
    return True


class _StoreOnce(argparse.Action):
    def __call__(self, parser, namespace, values, option_string=None):
        if getattr(namespace, self.dest, None) is not None:
            parser.error(f'{option_string} can only be supplied once')
        setattr(namespace, self.dest, True if self.nargs == 0 else values)


def main(argv=None, *, transport=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument('vault')
    parser.add_argument('--scope', required=True, action=_StoreOnce)
    parser.add_argument('--max-pairs', type=int, action=_StoreOnce)
    parser.add_argument('--openai', action=_StoreOnce, nargs=0)
    parser.add_argument('--model', action=_StoreOnce)
    parser.add_argument('--input-usd-per-million', action=_StoreOnce)
    parser.add_argument('--output-usd-per-million', action=_StoreOnce)
    parser.add_argument('--budget-usd', action=_StoreOnce)
    parser.add_argument('--expires-at', action=_StoreOnce)
    parser.add_argument('--budget-db', action=_StoreOnce)
    try:
        args = parser.parse_args(argv)
        paid_options = (args.model, args.input_usd_per_million, args.output_usd_per_million,
                        args.budget_usd, args.expires_at, args.budget_db)
        if args.openai:
            if not all(paid_options):
                raise ValueError('All OpenAI budget and model options are required')
            from .audit_openai import OpenAIConfig, compare_candidates
            config = OpenAIConfig.from_args(args, os.environ.get('ZATEYA_AUDIT_OPENAI_KEY'))
            config.validate()
        elif any(value is not None for value in paid_options):
            raise ValueError('OpenAI options require --openai')
        max_pairs = 20 if args.max_pairs is None else args.max_pairs
        report = audit(args.vault, args.scope, max_pairs=max_pairs)
        if args.openai:
            report = compare_candidates(args.vault, args.scope, report, config, transport=transport)
    except SystemExit as exc:
        return exc.code
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    print(json.dumps(report, ensure_ascii=False))
    return 0


if __name__ == '__main__':
    sys.exit(main())
