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
import time

logger = logging.getLogger(__name__)


class GitSync:
    def __init__(self, vault: Path, metrics=None, *, pr_mode=False):
        self.vault = Path(vault).resolve()
        self.queue = self.vault / 'Затея/.sync'
        self.last_result = {'status': 'idle'}
        self.metrics = metrics
        self.pr_mode = pr_mode

    def _git(self, *args, check=True):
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
        return subprocess.run(['git', '-C', str(self.vault), *args], env=env,
                              text=True, capture_output=True, timeout=30, check=check)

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

    def _sync(self):
        tasks = []
        for path in self.queue.glob('*.json'):
            if path.is_symlink():
                raise ValueError('symlink task')
            data = json.loads(path.read_text())
            tasks.append((data['created_ns'], path, data))
        if not tasks:
            return self._refresh()
        # Later publications supersede earlier hashes of the same page.
        files = {}
        for _, _, task in sorted(tasks):
            files.update(task['files'])
        if not files:
            raise ValueError('empty publication')
        for relative, expected in files.items():
            parts = Path(relative).parts
            if (len(parts) < 2 or parts[0] != 'Затея' or '..' in parts or
                    '.sync' in parts or not relative.endswith('.md')):
                raise ValueError('unmanaged path')
            path = self.vault
            for part in parts:
                path = path / part
                if path.is_symlink():
                    raise ValueError('symlink page')
            if hashlib.sha256(path.read_bytes()).hexdigest() != expected:
                raise ValueError('unpublished edit')
        # Refuse detached HEAD, another repository root, and merge conflicts.
        if Path(self._git('rev-parse', '--show-toplevel').stdout.strip()).resolve() != self.vault:
            raise ValueError('wrong repository')
        branch = self._git('symbolic-ref', '--quiet', '--short', 'HEAD').stdout.strip()
        if self.pr_mode and branch != 'main':
            raise ValueError('PR sync requires main checkout')
        if self._git('ls-files', '-u').stdout:
            raise ValueError('unmerged index')
        paths = sorted(files)
        dirty = self._git('status', '--porcelain', '--', *paths).stdout
        if dirty:
            # --only commits these working-tree paths while retaining other staged files.
            self._git('add', '--', *paths)
            self._git('commit', '--only', '-m', f'voice: publish {len(tasks)} Obsidian update(s)', '--', *paths)
        self._refresh()
        revision = self._git('rev-parse', 'HEAD').stdout.strip()
        if self.pr_mode:
            # Keep the outbox until the checked PR is merged into main.
            # The merge must preserve ancestry; do not squash this branch.
            remote = self._git('rev-parse', 'FETCH_HEAD').stdout.strip()
            if self._git('merge-base', '--is-ancestor', revision, remote,
                         check=False).returncode != 0:
                self._git('push', 'origin', 'HEAD:refs/heads/sync/zateya')
                return {'status': 'pending', 'commit': revision, 'updates': len(tasks)}
        else:
            self._git('push', 'origin', f'HEAD:refs/heads/{branch}')
        for _, path, _ in tasks:
            path.unlink()
        return {'status': 'synced', 'commit': revision, 'updates': len(tasks)}

    def _refresh(self):
        if Path(self._git('rev-parse', '--show-toplevel').stdout.strip()).resolve() != self.vault:
            raise ValueError('wrong repository')
        branch = self._git('symbolic-ref', '--quiet', '--short', 'HEAD').stdout.strip()
        if self._git('ls-files', '-u').stdout:
            raise ValueError('unmerged index')
        self._git('fetch', 'origin', f'refs/heads/{branch}')
        remote = self._git('rev-parse', 'FETCH_HEAD').stdout.strip()
        head = self._git('rev-parse', 'HEAD').stdout.strip()
        if remote == head or self._git('merge-base', '--is-ancestor', remote, head, check=False).returncode == 0:
            return {'status': 'idle'}
        if self._git('merge-base', '--is-ancestor', head, remote, check=False).returncode == 0:
            self._git('merge', '--ff-only', remote)
            return {'status': 'updated'}
        # Inspect the merge before touching HEAD or the index. Real conflicts stay visible.
        if self._git('merge-tree', '--write-tree', head, remote, check=False).returncode != 0:
            raise ValueError('conflicting remote changes')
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
