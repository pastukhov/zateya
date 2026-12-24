"""Bounded local Markdown fragment index, independent of the voice gateway."""
from __future__ import annotations

import argparse
from contextlib import contextmanager, closing
import json
import os
from pathlib import Path
import sqlite3
from ..postgres import db as storage
import stat
import sys

from .audit import (
    _DIRECTORY_FLAGS, _ReadError, _Scan, _StoreOnce, _directory, _document, _read_markdown, _relative_parts,
)
from .index_fragments import fragments
from .retrieval import canonical_link, terms


_APPLICATION_ID = 0x5A494458  # ZIDX
_VERSION = 1
_MAX_QUERY_WORDS = 256
_MAX_FRAGMENTS = 20_000
_MAX_WORD_ROWS = 300_000
_SCHEMA = (
    'CREATE TABLE binding(id INTEGER PRIMARY KEY CHECK(id=1), vault TEXT NOT NULL, '
    'device TEXT NOT NULL, inode TEXT NOT NULL, scope TEXT NOT NULL)',
    'CREATE TABLE documents(path TEXT PRIMARY KEY, title TEXT NOT NULL, sha256 TEXT NOT NULL)',
    'CREATE TABLE fragments(id INTEGER PRIMARY KEY, path TEXT NOT NULL REFERENCES documents(path) '
    'ON DELETE CASCADE, paragraph INTEGER NOT NULL, quote TEXT NOT NULL, before TEXT NOT NULL, '
    'after TEXT NOT NULL, premise TEXT, verified_on TEXT, links TEXT NOT NULL)',
    'CREATE INDEX fragments_path ON fragments(path)',
    'CREATE TABLE words(word TEXT NOT NULL, fragment_id INTEGER NOT NULL REFERENCES fragments(id) '
    'ON DELETE CASCADE, weight INTEGER NOT NULL, PRIMARY KEY(word, fragment_id))',
    'CREATE INDEX words_fragment ON words(fragment_id)',
)


@contextmanager
def _below(descriptor, parts):
    current = os.dup(descriptor)
    try:
        for part in parts:
            child = os.open(part, _DIRECTORY_FLAGS, dir_fd=current)
            os.close(current)
            current = child
        yield current
    finally:
        os.close(current)


def _directory_identity(descriptor):
    info = os.fstat(descriptor)
    return info.st_dev, info.st_ino


class _IndexScan(_Scan):
    def __init__(self, *, roots=None, **limits):
        super().__init__(**limits)
        self.roots = roots
        self.scope_depth = None

    def _walk_roots(self, descriptor, parts):
        for name in self.roots:
            try:
                child = os.open(name, _DIRECTORY_FLAGS, dir_fd=descriptor)
            except FileNotFoundError:
                continue
            except OSError:
                self._skip('read_error')
                continue
            try:
                self.walk(child, (*parts, name))
            finally:
                os.close(child)
            if self.stopped:
                break

    def walk(self, descriptor, parts):
        before = os.fstat(descriptor)
        if self.roots is not None and self.scope_depth is None:
            self.scope_depth = len(parts)
            self._walk_roots(descriptor, parts)
        else:
            super().walk(descriptor, parts)
        after = os.fstat(descriptor)
        if (before.st_mtime_ns, before.st_ctime_ns) != (after.st_mtime_ns, after.st_ctime_ns):
            self._skip('changed_directory')


def _check_state_file(path):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise ValueError('Index state must use regular files without links')
    if info.st_mode & 0o077:
        raise ValueError('Index state must not be accessible to group or other users')
    return info.st_dev, info.st_ino


def _check_sidecars(path):
    for suffix in ('-journal', '-wal', '-shm'):
        _check_state_file(path.with_name(path.name + suffix))


def _state_path(vault, db):
    path = Path(db)
    if (not path.is_absolute() or '..' in path.parts or path.resolve() != path
            or path.is_relative_to(vault)):
        raise ValueError('Index database requires an absolute nonsymlink path outside the vault')
    with _directory(path.parent, ()) as parent:
        _check_state_file(path)
        _check_sidecars(path)
        fd = os.open(path.name, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK,
                     0o600, dir_fd=parent)
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise ValueError('Index database must be a regular file without links')
            if info.st_mode & 0o077:
                raise ValueError('Index database must not be accessible to group or other users')
        finally:
            os.close(fd)
    return path, (info.st_dev, info.st_ino)


def _check_database(path, identity):
    if path.resolve() != path or _check_state_file(path) != identity:
        raise ValueError('Index database changed during synchronization')
    _check_sidecars(path)


def _bind(connection, binding):
    if storage.enabled():
        rows = connection.execute("SELECT vault,device,inode,scope FROM binding").fetchall()
        if not rows:
            connection.execute('INSERT INTO binding VALUES (1, ?, ?, ?, ?)', binding)
        elif rows != [binding]:
            raise ValueError('Index database belongs to a different vault or scope')
        return
    application = connection.execute('PRAGMA application_id').fetchone()[0]
    version = connection.execute('PRAGMA user_version').fetchone()[0]
    if application == 0 and version == 0:
        if connection.execute('SELECT name FROM sqlite_master LIMIT 1').fetchone():
            raise ValueError('Database belongs to a different application')
        for statement in _SCHEMA:
            connection.execute(statement)
        connection.execute(f'PRAGMA application_id={_APPLICATION_ID}')
        connection.execute(f'PRAGMA user_version={_VERSION}')
        connection.execute('INSERT INTO binding VALUES (1, ?, ?, ?, ?)', binding)
    elif application != _APPLICATION_ID or version != _VERSION:
        raise ValueError('Unsupported index database application or version')
    elif connection.execute('SELECT vault,device,inode,scope FROM binding').fetchall() != [binding]:
        raise ValueError('Index database belongs to a different vault or scope')


def _check_index_size(fragment_count, word_count, max_words=None):
    if fragment_count > _MAX_FRAGMENTS:
        raise ValueError('Index fragment limit exceeded; synchronization rolled back')
    if word_count > (_MAX_WORD_ROWS if max_words is None else max_words):
        raise ValueError('Index word limit exceeded; synchronization rolled back')


def _store(connection, document, fragment_count, word_count, max_words=None):
    connection.execute('INSERT INTO documents VALUES (?, ?, ?)',
                       (document.path, document.title, document.sha256))
    for fragment in fragments(document.content):
        quote = fragment['quote']
        if not quote.strip():
            continue
        if quote not in document.content:
            raise ValueError('Invalid source fragment')
        fragment_count += 1
        _check_index_size(fragment_count, word_count, max_words)
        adjacent = ' '.join((document.title, *document.aliases, fragment['before'], fragment['after'],
                             fragment['premise'] or '', fragment['verified_on'] or '', *fragment['links']))
        weights = dict.fromkeys(terms(adjacent), 1)
        weights.update(dict.fromkeys(terms(quote), 2))
        word_count += len(weights)
        _check_index_size(fragment_count, word_count, max_words)
        cursor = connection.execute(
            'INSERT INTO fragments(path,paragraph,quote,before,after,premise,verified_on,links) '
            'VALUES (?,?,?,?,?,?,?,?)' + (' RETURNING id' if storage.enabled() else ''),
            (document.path, fragment['paragraph'], quote, fragment['before'], fragment['after'],
             fragment['premise'], fragment['verified_on'], json.dumps(fragment['links'], ensure_ascii=False)),
        )
        fragment_id = cursor.fetchone()[0] if storage.enabled() else cursor.lastrowid
        connection.executemany('INSERT INTO words VALUES (?, ?, ?)',
                               ((word, fragment_id, weight) for word, weight in weights.items()))
    return fragment_count, word_count


def _count(connection, table):
    return connection.execute(f'SELECT COUNT(*) FROM {table}').fetchone()[0]


def _sync(connection, scan, max_words=None):
    connection.execute('CREATE TEMP TABLE current_documents(path TEXT PRIMARY KEY)')
    existing = dict(connection.execute('SELECT path,sha256 FROM documents'))
    counters = dict(created=0, updated=0, reused=0, deleted=0)
    changed = []
    for document in scan.documents:
        connection.execute('INSERT INTO current_documents VALUES (?)', (document.path,))
        previous = existing.get(document.path)
        if previous == document.sha256:
            counters['reused'] += 1
        else:
            changed.append(document)
            connection.execute('DELETE FROM documents WHERE path=?', (document.path,))
            counters['created' if previous is None else 'updated'] += 1
    # Excluded entries are outside the eligible scope by definition. Other
    # skips may conceal files, so retain every document missing from the scan.
    truncated = bool(set(scan.skip_reasons) - {'excluded'})
    if not truncated:
        cursor = connection.execute('DELETE FROM documents WHERE path NOT IN (SELECT path FROM current_documents)')
        counters['deleted'] = cursor.rowcount
    fragment_count, word_count = _count(connection, 'fragments'), _count(connection, 'words')
    _check_index_size(fragment_count, word_count, max_words)
    for document in changed:
        fragment_count, word_count = _store(connection, document, fragment_count, word_count, max_words)
    documents = _count(connection, 'documents')
    current_fragments = connection.execute(
        'SELECT COUNT(*) FROM fragments JOIN current_documents USING(path)').fetchone()[0]
    return dict(**counters, documents=documents, fragments=fragment_count, words=word_count, coverage=dict(
        read_files=len(scan.documents), scanned_files=scan.attempted_files, skipped_files=scan.skipped_files,
        skipped_entries=scan.skipped_entries, visited_entries=scan.visited_entries, bytes_read=scan.bytes_read,
        skip_reasons=dict(scan.skip_reasons), truncated=truncated,
        retained_unverified_documents=documents - len(scan.documents), current_fragments=current_fragments,
        max_index_fragments=_MAX_FRAGMENTS, max_index_words=_MAX_WORD_ROWS if max_words is None else max_words,
    ))


def _read_current(root, scope, path, sha256, cap):
    try:
        parts = _relative_parts(path)
        if (len(parts) <= len(scope) or parts[:len(scope)] != scope or path != '/'.join(parts)
                or not parts[-1].lower().endswith('.md')):
            return None
        with _below(root, parts[:-1]) as parent:
            document = _document(path, _read_markdown(parent, parts[-1], cap))
        if document.sha256 == sha256:
            return document
    except (OSError, ValueError, UnicodeError, _ReadError):
        pass
    return None


def _fragment_identity(fragment):
    return (fragment['paragraph'], fragment['quote'], fragment['before'], fragment['after'],
            fragment['premise'], fragment['verified_on'], tuple(fragment['links']))


def _search(connection, root, scope, vault_name, query, limit, cap, incomplete):
    words = sorted(set(terms(query)))
    if len(words) > _MAX_QUERY_WORDS:
        raise ValueError('Search query contains too many distinct words')
    results = []
    matched = unverified = 0
    if words:
        placeholders = ','.join('?' for _ in words)
        candidates = (
            'FROM words JOIN fragments ON words.fragment_id=fragments.id '
            'JOIN current_documents USING(path) JOIN documents USING(path) '
            f'WHERE words.word IN ({placeholders})'
        )
        matched = connection.execute('SELECT COUNT(DISTINCT fragments.id) ' + candidates, words).fetchone()[0]
        rows = connection.execute(
            'SELECT fragments.path, title, sha256, paragraph, quote, before, after, premise, verified_on, links, '
            'SUM(weight) AS score ' + candidates + ' GROUP BY fragments.id, documents.path '
            'ORDER BY score DESC, fragments.path, paragraph, fragments.id', words,
        )
        checked = {}
        for path, title, sha256, paragraph, quote, before, after, premise, verified_on, links, score in rows:
            if path not in checked:
                document = _read_current(root, scope, path, sha256, cap)
                checked[path] = (
                    document, {_fragment_identity(fragment) for fragment in fragments(document.content)}
                    if document is not None else set(),
                )
            document, verified = checked[path]
            try:
                targets = json.loads(links)
                if not isinstance(targets, list) or not all(isinstance(target, str) for target in targets):
                    raise ValueError
                identity = (paragraph, quote, before, after, premise, verified_on, tuple(targets))
            except (TypeError, ValueError):
                unverified += 1
                continue
            if document is None or document.title != title or not quote.strip() or identity not in verified:
                unverified += 1
                continue
            results.append(dict(path=path, title=title, link=canonical_link(vault_name, path), sha256=sha256,
                                paragraph=paragraph, quote=quote, before=before, after=after, premise=premise,
                                verified_on=verified_on, links=targets, score=score))
            if len(results) >= limit:
                break
    return results, dict(matched_fragments=matched, returned_fragments=len(results),
                         unverified_fragments=unverified, truncated=incomplete or len(results) < matched)


def _vault_name(vault, requested):
    name = vault.name if requested is None else requested
    if not name.strip() or name in ('.', '..') or '/' in name or '\\' in name or '\0' in name:
        raise ValueError('Vault name must be a nonempty simple name')
    return name


def run_index(vault, scope, db, *, query=None, limit=8, vault_name=None,
              max_files=300, max_file_bytes=131072, max_total_bytes=4_000_000, max_depth=16, max_entries=10000,
              roots=None, after_sync=None, max_words=None):
    """Synchronize once under a write transaction and optionally return verified lexical hits."""
    limits = dict(max_files=max_files, max_file_bytes=max_file_bytes, max_total_bytes=max_total_bytes,
                  max_depth=max_depth, max_entries=max_entries)
    if any(type(value) is not int or value <= 0 for value in limits.values()):
        raise ValueError('Index scan limits must be positive integers')
    if type(limit) is not int or not 1 <= limit <= 100:
        raise ValueError('Search limit must be between 1 and 100')
    parts = _relative_parts(scope)
    if max_words is not None and (type(max_words) is not int or max_words <= 0):
        raise ValueError('Index word limit must be a positive integer')
    if roots is not None and (not isinstance(roots, (list, tuple)) or not roots
                              or len(roots) != len(set(roots))
                              or any(_relative_parts(root) != (root,) for root in roots)):
        raise ValueError('Index roots must be unique directory names')
    if len(parts) > max_depth:
        raise ValueError('Scope exceeds depth limit')
    vault = Path(vault).absolute()
    name = _vault_name(vault, vault_name)
    try:
        with _directory(vault, ()) as root, _below(root, parts) as directory:
            root_id = _directory_identity(root)
            scope_id = _directory_identity(directory)
            binding_scope = '/'.join(parts)
            if roots is not None:
                binding_scope = '/' + json.dumps([binding_scope, list(roots)], ensure_ascii=False)
            binding = (str(vault), *map(str, root_id), binding_scope)
            path, database_id = (db, None) if storage.enabled() else _state_path(vault, db)
            with closing(storage.connect(path, timeout=10, isolation_level=None)) as connection:
                if not storage.enabled():
                    connection.execute('PRAGMA foreign_keys=ON')
                    connection.execute('PRAGMA synchronous=FULL')
                    connection.execute('PRAGMA temp_store=MEMORY')
                connection.execute('BEGIN IMMEDIATE')
                try:
                    if not storage.enabled():
                        _check_database(path, database_id)
                    _bind(connection, binding)
                    scan = _IndexScan(roots=roots, **limits)
                    scan.walk(directory, parts)
                    report = _sync(connection, scan, max_words)
                    report['coverage'].update(limits)
                    if after_sync is not None:
                        report.update(after_sync(connection, report))
                    if query is not None:
                        report['results'], report['search'] = _search(
                            connection, root, parts, name, query, limit, max_file_bytes, report['coverage']['truncated'])
                    # Reject a replaced vault or scope before committing the new state.
                    with _directory(vault, ()) as current, _below(current, parts) as current_scope:
                        if _directory_identity(current) != root_id or _directory_identity(current_scope) != scope_id:
                            raise ValueError('Vault or scope changed during indexing')
                    if not storage.enabled():
                        _check_database(path, database_id)
                    connection.commit()
                except BaseException:
                    connection.rollback()
                    raise
    except (OSError, sqlite3.Error, RuntimeError) as exc:
        raise ValueError('Unable to safely open or update the local index') from exc
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument('vault')
    parser.add_argument('--scope', required=True, action=_StoreOnce)
    parser.add_argument('--db', required=True, action=_StoreOnce)
    parser.add_argument('--query', action=_StoreOnce)
    parser.add_argument('--limit', type=int, action=_StoreOnce)
    parser.add_argument('--vault-name', action=_StoreOnce)
    try:
        args = parser.parse_args(argv)
        limit = 8 if args.limit is None else args.limit
        report = run_index(args.vault, args.scope, args.db, query=args.query, limit=limit,
                           vault_name=args.vault_name)
    except SystemExit as exc:
        return exc.code
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    print(json.dumps(report, ensure_ascii=False))
    return 0


if __name__ == '__main__':
    sys.exit(main())
