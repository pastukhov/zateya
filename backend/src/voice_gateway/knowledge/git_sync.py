"""Host-side Git outbox consumer. Credentials never enter the voice container."""
from __future__ import annotations

import asyncio
import fcntl
import hashlib
import json
import logging
import os
from pathlib import Path
import subprocess
import tempfile
import time

logger = logging.getLogger(__name__)


class GitSync:
    def __init__(self, vault: Path, metrics=None, *, pr_mode=False):
        self.vault = Path(vault).resolve()
        self.queue = self.vault / 'Затея/.sync'
        self.last_result = {'status': 'idle'}
        self.metrics = metrics
        self.pr_mode = pr_mode

    def _git(self, *args, check=True, text=True):
        # Git and SSH do not need provider or device credentials from the gateway.
        env = {key: os.environ[key] for key in ('PATH', 'HOME', 'LANG', 'LC_ALL', 'SSH_AUTH_SOCK')
               if os.environ.get(key)}
        env.update({
            'GIT_TERMINAL_PROMPT': '0',
            'GIT_AUTHOR_NAME': os.environ.get('GIT_AUTHOR_NAME', 'Затея'),
            'GIT_AUTHOR_EMAIL': os.environ.get('GIT_AUTHOR_EMAIL', 'zateya@localhost'),
            'GIT_COMMITTER_NAME': os.environ.get('GIT_COMMITTER_NAME', 'Затея'),
            'GIT_COMMITTER_EMAIL': os.environ.get('GIT_COMMITTER_EMAIL', 'zateya@localhost'),
            'GIT_SSH_COMMAND': os.environ.get('GIT_SSH_COMMAND') or
                'ssh -o BatchMode=yes -o ConnectTimeout=10',
        })
        return subprocess.run(['git', '--literal-pathspecs', '--no-replace-objects',
                               '-C', str(self.vault), *args], env=env,
                              text=text, capture_output=True, timeout=30, check=check)

    def run_once(self):
        started = time.monotonic()
        try:
            if self.queue.is_symlink():
                raise ValueError('symlink queue')
            self.queue.mkdir(parents=True, exist_ok=True)
            descriptor = os.open(self.queue / 'writer.lock', os.O_CREAT | os.O_RDWR, 0o660)
            if os.fstat(descriptor).st_uid == os.getuid():
                os.fchmod(descriptor, 0o660)
            with os.fdopen(descriptor, 'a') as lock:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                result = self._sync()
        except BlockingIOError:
            result = {'status': 'busy'}
        except (subprocess.SubprocessError, OSError):
            result = {'status': 'retry'}
        except (ValueError, KeyError, TypeError):
            result = {'status': 'conflict'}
        self.last_result = result
        if self.metrics is not None:
            self.metrics.git_sync_total.labels(status=result['status']).inc()
            if result['status'] in ('idle', 'updated', 'synced'):
                self.metrics.git_last_success.set(time.time())
        return result

    def _proposal_state(self):
        path = self.queue / 'proposal-state'
        if path.is_symlink():
            raise ValueError('symlink proposal state')
        state = json.loads(path.read_text()) if path.exists() else {'paths': {}, 'tasks': {}}
        if (not isinstance(state, dict) or set(state) != {'paths', 'tasks'} or
                any(not isinstance(records, dict) or
                    any(not isinstance(record, dict) for record in records.values())
                    for records in state.values())):
            raise ValueError('invalid proposal state')
        return state

    def _save_proposal_state(self, records):
        path = self.queue / 'proposal-state'
        # This is separate from the writer's immutable journaled tasks.
        # Publish atomically and durably before any Git merge changes bytes.
        data = json.dumps(records, ensure_ascii=False, sort_keys=True)
        if path.exists() and path.read_text() == data:
            return
        fd, temporary = tempfile.mkstemp(prefix='.proposal-', dir=self.queue)
        try:
            with os.fdopen(fd, 'w') as stream:
                stream.write(data)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, path)
            descriptor = os.open(self.queue, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(descriptor)
            finally:
                os.close(descriptor)
        finally:
            Path(temporary).unlink(missing_ok=True)

    def _main_revision(self):
        return self._remote_revision('main')

    def _remote_revision(self, branch):
        self._git('fetch', 'origin', f'refs/heads/{branch}')
        return self._git('rev-parse', 'FETCH_HEAD').stdout.strip()

    def _validate_publication_history(self, head, remote, digests):
        # A tip diff would miss private content committed and later reverted.
        revisions = self._git('rev-list', '--parents', head, f'^{remote}').stdout
        for line in revisions.splitlines():
            commit, *parents = line.split()
            if len(parents) == 2:
                # Remote history may add arbitrary pages. A local merge may
                # only incorporate a trusted remote revision without edits.
                if self._git('merge-base', '--is-ancestor', parents[1], remote,
                             check=False).returncode != 0:
                    raise ValueError('unexpected merge parent')
                merged = self._git('merge-tree', '--write-tree', *parents, check=False)
                tree = self._git('rev-parse', f'{commit}^{{tree}}').stdout.strip()
                if merged.returncode != 0 or merged.stdout.strip() != tree:
                    raise ValueError('unexpected merge contents')
                continue
            if len(parents) != 1:
                raise ValueError('unexpected local root or merge')
            diff = self._git('diff-tree', '--no-commit-id', '--no-renames', '--no-abbrev',
                             '--ignore-submodules=none', '--raw', '-r', '-z', parents[0], commit,
                             text=False).stdout
            if not diff:
                raise ValueError('unexpected empty local commit')
            fields = iter(diff[:-1].split(b'\0'))
            for metadata, raw_path in zip(fields, fields, strict=True):
                relative = os.fsdecode(raw_path)
                _, mode, _, blob, _ = metadata.split()
                if mode != b'100644' or relative not in digests:
                    raise ValueError('unpublished path in local history')
                content = self._git('cat-file', 'blob', blob.decode(), text=False).stdout
                if hashlib.sha256(content).hexdigest() not in digests[relative]:
                    raise ValueError('unpublished page in local history')

    def _ack_delivered(self, tasks, receipts):
        # A receipt is written before pushing its exact proposal. Main history,
        # not current file bytes, is the evidence of delivery. A later delete
        # or rename is legitimate maintenance, not an unpublished edit.
        matching = [(created, path, task) for created, path, task in tasks
                    if receipts.get(path.name, {}).get('task') == task]
        if not matching:
            return tasks, 0, None
        remote = self._main_revision()
        delivered = set()
        for _, path, _ in sorted(matching):
            commit = receipts[path.name]['commit']
            if self._git('merge-base', '--is-ancestor', commit, remote,
                         check=False).returncode == 0:
                path.unlink()
                delivered.add(path)
        return [entry for entry in tasks if entry[1] not in delivered], len(delivered), remote

    def _sync(self):
        tasks = []
        for path in self.queue.glob('*.json'):
            if path.is_symlink():
                raise ValueError('symlink task')
            data = json.loads(path.read_text())
            tasks.append((data['created_ns'], path, data))
        if not tasks:
            return self._refresh()
        # Refuse detached HEAD, another repository root, and merge conflicts.
        if Path(self._git('rev-parse', '--show-toplevel').stdout.strip()).resolve() != self.vault:
            raise ValueError('wrong repository')
        branch = self._git('symbolic-ref', '--quiet', '--short', 'HEAD').stdout.strip()
        if self.pr_mode and branch != 'main':
            raise ValueError('PR sync requires main checkout')
        if self._git('ls-files', '-u').stdout:
            raise ValueError('unmerged index')

        state = self._proposal_state() if self.pr_mode else {'paths': {}, 'tasks': {}}
        delivered, remote = 0, None
        if self.pr_mode:
            tasks, delivered, remote = self._ack_delivered(tasks, state['tasks'])
            if not tasks:
                self._refresh(remote=remote)
                (self.queue / 'proposal-state').unlink(missing_ok=True)
                revision = self._git('rev-parse', 'HEAD').stdout.strip()
                return {'status': 'synced', 'commit': revision, 'updates': delivered}
        # Later publications supersede earlier hashes of the same page.
        files = {}
        identities = {}
        digests = {}
        for created, task_path, task in sorted(tasks):
            for relative, digest in task['files'].items():
                parts = Path(relative).parts
                if (relative != Path(relative).as_posix() or '\0' in relative or
                        len(parts) < 2 or parts[0] != 'Затея' or '..' in parts or
                        '.sync' in parts or not relative.endswith('.md')):
                    raise ValueError('unmanaged path')
                files[relative] = digest
                identities[relative] = [task_path.name, created, digest]
                digests.setdefault(relative, set()).add(digest)
        proposal = state['paths']
        materialized = {}
        if not files:
            raise ValueError('empty publication')
        for relative, expected in files.items():
            path = self.vault
            for part in Path(relative).parts:
                path = path / part
                if path.is_symlink():
                    raise ValueError('symlink page')
            actual = hashlib.sha256(path.read_bytes()).hexdigest()
            record = proposal.get(relative, {})
            if record.get('task') == identities[relative]:
                # A clean merge may legitimately change a committed page.
                # Accept only bytes recorded for this exact task, on a
                # descendant of its proposal. A new task has its own identity.
                if (actual not in record.get('digests', ()) or
                        self._git('status', '--porcelain', '--', relative).stdout or
                        self._git('merge-base', '--is-ancestor', record['base'], 'HEAD',
                                  check=False).returncode != 0):
                    raise ValueError('unpublished edit')
            elif actual != expected:
                raise ValueError('unpublished edit')
            materialized[relative] = actual
        paths = sorted(files)
        dirty = self._git('status', '--porcelain', '--', *paths).stdout
        if dirty:
            # --only commits these working-tree paths while retaining other staged files.
            self._git('add', '--', *paths)
            self._git('commit', '--only', '-m', f'voice: publish {len(tasks)} Obsidian update(s)', '--', *paths)
        base = self._git('rev-parse', 'HEAD').stdout.strip()
        if remote is None:
            remote = self._remote_revision(branch)
        self._validate_publication_history(base, remote, digests)
        for relative, actual in materialized.items():
            content = self._git('show', f'{base}:{relative}', text=False, check=False)
            if content.returncode != 0 or hashlib.sha256(content.stdout).hexdigest() != actual:
                raise ValueError('queued page differs from commit')
        before_merge = None
        if self.pr_mode:
            records = {relative: {'task': identities[relative], 'base': base,
                                  'digests': [materialized[relative]]}
                       for relative in paths}
            receipts = {path.name: state['tasks'][path.name]
                        for _, path, task in tasks
                        if state['tasks'].get(path.name, {}).get('task') == task}
            state = {'paths': records, 'tasks': receipts}
            self._save_proposal_state(state)

            def before_merge(tree):
                # Write both pre- and post-merge hashes before Git mutates
                # the working tree; a crash at either side is recoverable.
                for relative, record in records.items():
                    content = self._git('show', f'{tree}:{relative}', text=False, check=False)
                    if content.returncode != 0:
                        # An undelivered path removed/renamed remotely cannot
                        # be silently resurrected or acknowledged.
                        raise ValueError('queued page absent from merge tree')
                    digest = hashlib.sha256(content.stdout).hexdigest()
                    if digest not in record['digests']:
                        record['digests'].append(digest)
                self._save_proposal_state(state)

        self._refresh(before_merge=before_merge, remote=remote)
        revision = self._git('rev-parse', 'HEAD').stdout.strip()
        if revision != base:
            self._validate_publication_history(revision, remote, digests)
        if self.pr_mode:
            # Keep existing exact delivery receipts for unacknowledged tasks;
            # record newer identities before pushing, even if the push fails.
            for _, path, task in tasks:
                state['tasks'].setdefault(path.name, {'task': task, 'commit': revision})
            self._save_proposal_state(state)
            # Keep the outbox until the checked PR is merged into main.
            # The merge must preserve ancestry; do not squash this branch.
            if self._git('merge-base', '--is-ancestor', revision, remote,
                         check=False).returncode != 0:
                self._git('push', '--no-follow-tags', 'origin', f'{revision}:refs/heads/sync/zateya')
                return {'status': 'pending', 'commit': revision, 'updates': len(tasks)}
        else:
            self._git('push', '--no-follow-tags', 'origin', f'{revision}:refs/heads/{branch}')
        for _, path, _ in sorted(tasks):
            path.unlink()
        if self.pr_mode:
            (self.queue / 'proposal-state').unlink(missing_ok=True)
        return {'status': 'synced', 'commit': revision, 'updates': len(tasks) + delivered}

    def _refresh(self, before_merge=None, remote=None):
        if Path(self._git('rev-parse', '--show-toplevel').stdout.strip()).resolve() != self.vault:
            raise ValueError('wrong repository')
        branch = self._git('symbolic-ref', '--quiet', '--short', 'HEAD').stdout.strip()
        if self._git('ls-files', '-u').stdout:
            raise ValueError('unmerged index')
        if remote is None:
            remote = self._remote_revision(branch)
        head = self._git('rev-parse', 'HEAD').stdout.strip()
        if remote == head or self._git('merge-base', '--is-ancestor', remote, head, check=False).returncode == 0:
            return {'status': 'idle'}
        if self._git('merge-base', '--is-ancestor', head, remote, check=False).returncode == 0:
            if before_merge is not None:
                before_merge(remote)
            self._git('merge', '--ff-only', remote)
            return {'status': 'updated'}
        # Inspect the merge before touching HEAD or the index. Real conflicts stay visible.
        merged = self._git('merge-tree', '--write-tree', head, remote, check=False)
        if merged.returncode != 0:
            raise ValueError('conflicting remote changes')
        if before_merge is not None:
            before_merge(merged.stdout.splitlines()[0])
        self._git('merge', '--no-edit', remote)
        return {'status': 'updated'}

    async def run(self):
        previous_status = None
        while True:
            result = await asyncio.to_thread(self.run_once)
            if result['status'] not in ('idle', 'busy') and result['status'] != previous_status:
                logger.info('Obsidian Git synchronization: %s', result['status'])
            previous_status = result['status']
            await asyncio.sleep(15)
