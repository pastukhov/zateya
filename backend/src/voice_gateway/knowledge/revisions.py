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
        if prior and known.get((path, prior)) != active[path]:
            changed.add(path)
    if updates:
        db.executemany('INSERT INTO live_revisions VALUES(?,?,?) ON CONFLICT DO NOTHING', updates)
    aliases = {(path, raw): docs[path].sha256 for (path, raw), body in known.items()
               if body == active.get(path)}
    return changed, aliases
