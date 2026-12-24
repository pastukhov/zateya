"""Preserve original evidence when only frontmatter or generated links change."""
import hashlib
import subprocess

from .live_compare import _clean


def digest(path, text):
    return hashlib.sha256(_clean(path, text).strip().encode()).hexdigest()


def historical(vault, path, sha):
    # Once per legacy mismatch. Only trust a blob with the recorded full hash.
    if not (vault / '.git').is_dir():
        return None

    def git(*args):
        return subprocess.check_output(
            ['git', '--literal-pathspecs', '-c', 'safe.directory=' + str(vault),
             '-c', 'core.hooksPath=/dev/null', *args], cwd=vault, timeout=3,
            env={'PATH': '/usr/bin:/bin', 'GIT_NO_LAZY_FETCH': '1', 'GIT_CONFIG_NOSYSTEM': '1'},
            stderr=subprocess.DEVNULL)

    try:
        for commit in git('log', '-40', '--format=%H', '--', path).splitlines():
            target = commit.decode() + ':' + path
            if int(git('cat-file', '-s', target)) > 524288:
                continue
            raw = git('cat-file', 'blob', target)
            if hashlib.sha256(raw).hexdigest() == sha:
                return digest(path, raw.decode())
    except (OSError, ValueError, subprocess.SubprocessError):
        pass
    return None


def prepare(db, vault, texts, docs):
    db.execute('''CREATE TABLE IF NOT EXISTS live_revisions(
        path TEXT, raw TEXT, body TEXT NOT NULL, PRIMARY KEY(path,raw))''')
    db.execute("""CREATE TABLE IF NOT EXISTS live_attempts(
        path TEXT, body TEXT, status TEXT NOT NULL, PRIMARY KEY(path,body))""")
    held = {(p, b): state for p, b, state in db.execute('SELECT path,body,status FROM live_attempts')}
    known = {(path, raw): body for path, raw, body in db.execute('SELECT path,raw,body FROM live_revisions')}
    seen = {path: (sha, status) for path, sha, status in db.execute('SELECT path,sha,status FROM live_seen')}
    updates = []
    active = {}
    changed = set()
    for path, text in texts.items():
        raw = docs[path].sha256
        prior, status = seen.get(path, (None, None))
        for sha in dict.fromkeys((raw, prior)):
            if sha is None or (path, sha) in known:
                continue
            body = digest(path, text) if sha == raw else historical(vault, path, sha)
            if body is None:
                continue
            known[path, sha] = body
            updates.append((path, sha, body))
        active[path] = known[path, raw]
        if status in ('started', 'failed') and (path, prior) not in known:
            # An interrupted legacy request may have been billed. Hold it for manual review.
            continue
        if status in ('started', 'failed'):
            key = path, known[path, prior]
            if key not in held:
                db.execute('INSERT INTO live_attempts VALUES(?,?,?)', (*key, status))
                held[key] = status
        if (path, active[path]) in held:
            if known.get((path, prior)) != active[path]:
                db.execute('UPDATE live_seen SET sha=?,status=? WHERE path=?',
                           (raw, held[path, active[path]], path))
            continue
        if prior and known.get((path, prior)) != active[path]:
            changed.add(path)
    if updates:
        db.executemany('INSERT INTO live_revisions VALUES(?,?,?) ON CONFLICT DO NOTHING', updates)
    aliases = {(path, raw): docs[path].sha256 for (path, raw), body in known.items()
               if body == active.get(path)}
    return changed, aliases


def remember_attempt(db, path, raw, status):
    body, = db.execute('SELECT body FROM live_revisions WHERE path=? AND raw=?', (path, raw)).fetchone()
    if status == 'done':
        db.execute('DELETE FROM live_attempts WHERE path=? AND body=?', (path, body))
    else:
        db.execute('''INSERT INTO live_attempts VALUES(?,?,?) ON CONFLICT(path,body)
                      DO UPDATE SET status=excluded.status''', (path, body, status))
    db.execute('''INSERT INTO live_seen VALUES(?,?,?) ON CONFLICT(path)
                  DO UPDATE SET sha=excluded.sha,status=excluded.status''', (path, raw, status))
