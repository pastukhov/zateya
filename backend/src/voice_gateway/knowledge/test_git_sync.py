import hashlib
import fcntl
import json
import subprocess
from pathlib import Path

import pytest

from backend.src.voice_gateway.knowledge.git_sync import GitSync


def git(root, *args):
    return subprocess.check_output(['git', '-C', str(root), *args], text=True).strip()


@pytest.fixture
def repo(tmp_path):
    remote = tmp_path / 'remote.git'
    subprocess.run(['git', 'init', '--bare', str(remote)], check=True, capture_output=True)
    root = tmp_path / 'vault';root.mkdir()
    git(root, 'init', '-b', 'main')
    git(root, 'config', 'user.name', 'Test')
    git(root, 'config', 'user.email', 'test@example.invalid')
    git(root, 'config', 'core.quotepath', 'false')
    (root/'initial.md').write_text('initial')
    git(root, 'add', '.')
    git(root, 'commit', '-m', 'initial')
    git(root, 'remote', 'add', 'origin', str(remote))
    git(root, 'push', '-u', 'origin', 'main')
    return root, remote


def enqueue(root, ident='1', content='idea', order=1, relative='Затея/ideas/idea.md'):
    page = root / relative;page.parent.mkdir(parents=True, exist_ok=True)
    page.write_text(content)
    queue = root/'Затея/.sync';queue.mkdir(exist_ok=True)
    task = queue/f'{ident}.json'
    task.write_text(json.dumps(dict(id=ident, created_ns=order, files={
        relative: hashlib.sha256(content.encode()).hexdigest()})))
    return task


def test_sync_commits_and_pushes_only_published_pages_preserving_index(repo):
    root, remote = repo
    (root/'personal.md').write_text('private draft')
    git(root, 'add', 'personal.md')
    task = enqueue(root)
    result = GitSync(root).run_once()
    assert result['status'] == 'synced'
    assert git(root, 'diff', '--cached', '--name-only') == 'personal.md'
    assert git(root, 'show', '--pretty=', '--name-only', 'HEAD') == 'Затея/ideas/idea.md'
    assert git(remote, 'rev-parse', 'refs/heads/main') == git(root, 'rev-parse', 'HEAD')
    assert not task.exists()


def test_push_failure_retries_without_duplicate_commit(repo):
    root, remote = repo
    task = enqueue(root)
    git(root, 'remote', 'set-url', 'origin', str(remote) + '-offline')
    assert GitSync(root).run_once()['status'] == 'retry'
    assert task.exists()
    head = git(root, 'rev-parse', 'HEAD')
    git(root, 'remote', 'set-url', 'origin', str(remote))
    assert GitSync(root).run_once()['status'] == 'synced'
    assert git(root, 'rev-parse', 'HEAD') == head
    assert not task.exists()


def test_sync_coalesces_updates_but_blocks_unpublished_manual_changes(repo):
    root, remote = repo
    enqueue(root, 'first', 'old', 1)
    enqueue(root, 'second', 'new', 2)
    assert GitSync(root).run_once()['status'] == 'synced'
    task = enqueue(root, 'third', 'published', 3)
    (root/'Затея/ideas/idea.md').write_text('unpublished manual edit')
    before = git(root, 'rev-parse', 'HEAD')
    assert GitSync(root).run_once()['status'] == 'conflict'
    assert git(root, 'rev-parse', 'HEAD') == before
    assert task.exists()


def test_rejects_paths_outside_hermes_and_symlinks(repo):
    root, _ = repo
    task = enqueue(root)
    payload = json.loads(task.read_text())
    payload['files'] = {'personal.md': hashlib.sha256(b'private').hexdigest()}
    task.write_text(json.dumps(payload))
    assert GitSync(root).run_once()['status'] == 'conflict'
    task.unlink()
    task = enqueue(root)
    page = root/'Затея/ideas/idea.md';page.unlink()
    (root/'outside.md').write_text('idea')
    page.symlink_to(root/'outside.md')
    assert GitSync(root).run_once()['status'] == 'conflict'


def test_sync_respects_shared_writer_lock(repo):
    root, _ = repo
    enqueue(root)
    lock_path = root / 'Затея/.sync/writer.lock'
    descriptor = lock_path.open('a')
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        assert GitSync(root).run_once()['status'] == 'busy'
    finally:
        fcntl.flock(descriptor, fcntl.LOCK_UN)
        descriptor.close()
    assert GitSync(root).run_once()['status'] == 'synced'


def test_refresh_fast_forwards_remote_note_before_next_dictation(repo, tmp_path):
    root, remote = repo
    other = tmp_path / 'phone'
    git(tmp_path, 'clone', str(remote), str(other))
    git(other, 'checkout', 'main')
    git(other, 'config', 'user.name', 'Phone')
    git(other, 'config', 'user.email', 'phone@example.invalid')
    (other / 'phone.md').write_text('new context')
    git(other, 'add', 'phone.md')
    git(other, 'commit', '-m', 'phone note')
    git(other, 'push', 'origin', 'main')
    assert GitSync(root).run_once()['status'] == 'updated'
    assert (root / 'phone.md').read_text() == 'new context'


def test_sync_merges_disjoint_remote_note_before_pushing_capture(repo, tmp_path):
    root, remote = repo
    other = tmp_path / 'phone'
    git(tmp_path, 'clone', str(remote), str(other))
    git(other, 'checkout', 'main')
    git(other, 'config', 'user.name', 'Phone')
    git(other, 'config', 'user.email', 'phone@example.invalid')
    task = enqueue(root)
    git(other, 'checkout', '-b', 'phone-work')
    (other / 'phone.md').write_text('new context')
    git(other, 'add', 'phone.md')
    git(other, 'commit', '-m', 'phone note')
    git(other, 'push', 'origin', 'HEAD:main')
    assert GitSync(root).run_once()['status'] == 'synced'
    assert not task.exists()
    assert (root / 'phone.md').read_text() == 'new context'
    assert git(remote, 'show', 'main:Затея/ideas/idea.md') == 'idea'


def test_refresh_keeps_conflicting_local_and_remote_edits(repo, tmp_path):
    root, remote = repo
    other = tmp_path / 'phone'
    git(tmp_path, 'clone', str(remote), str(other))
    git(other, 'checkout', 'main')
    git(other, 'config', 'user.name', 'Phone')
    git(other, 'config', 'user.email', 'phone@example.invalid')
    (root / 'initial.md').write_text('local')
    git(root, 'add', 'initial.md')
    git(root, 'commit', '-m', 'local edit')
    (other / 'initial.md').write_text('phone')
    git(other, 'add', 'initial.md')
    git(other, 'commit', '-m', 'phone edit')
    git(other, 'push', 'origin', 'main')
    before = git(root, 'rev-parse', 'HEAD')
    assert GitSync(root).run_once()['status'] == 'conflict'
    assert git(root, 'rev-parse', 'HEAD') == before
    assert (root / 'initial.md').read_text() == 'local'
    assert not git(root, 'ls-files', '-u')

def test_pr_mode_pushes_only_proposal_and_keeps_outbox_until_main_merge(repo):
    root, remote = repo
    task = enqueue(root)
    main = git(remote, 'rev-parse', 'refs/heads/main')
    sync = GitSync(root, pr_mode=True)
    first = sync.run_once()
    assert first['status'] == 'pending'
    assert task.exists()
    head = git(root, 'rev-parse', 'HEAD')
    assert git(remote, 'rev-parse', 'refs/heads/main') == main
    assert git(remote, 'rev-parse', 'refs/heads/sync/zateya') == head
    assert sync.run_once()['status'] == 'pending'
    assert git(root, 'rev-parse', 'HEAD') == head
    # Simulate the GitHub merge preserving commit ancestry.
    git(remote, 'update-ref', 'refs/heads/main', head, main)
    assert sync.run_once()['status'] == 'synced'
    assert not task.exists()


def test_pr_mode_retries_failed_proposal_push_without_losing_outbox(repo):
    root, remote = repo
    task = enqueue(root)
    sync = GitSync(root, pr_mode=True)
    git(root, 'remote', 'set-url', 'origin', str(remote) + '-offline')
    assert sync.run_once()['status'] == 'retry'
    assert task.exists()
    head = git(root, 'rev-parse', 'HEAD')
    git(root, 'remote', 'set-url', 'origin', str(remote))
    assert sync.run_once()['status'] == 'pending'
    assert git(root, 'rev-parse', 'HEAD') == head
    assert task.exists()


@pytest.mark.parametrize("push_fails", [False, True])
def test_pr_mode_recovers_concurrent_same_page_merge_after_restart(repo, tmp_path, monkeypatch, push_fails):
    root, remote = repo
    page = root / 'Затея/ideas/idea.md'
    base = 'first\nseparator\nlast\n'
    enqueue(root, content=base).unlink()
    git(root, 'add', '--', 'Затея/ideas/idea.md')
    git(root, 'commit', '-m', 'base page')
    git(root, 'push', 'origin', 'main')
    other = tmp_path / 'phone'
    git(tmp_path, 'clone', '--branch', 'main', str(remote), str(other))
    git(other, 'config', 'user.name', 'Phone')
    git(other, 'config', 'user.email', 'phone@example.invalid')
    (other / 'Затея/ideas/idea.md').write_text('first\nseparator\nphone last\n')
    git(other, 'add', '--', 'Затея/ideas/idea.md')
    git(other, 'commit', '-m', 'phone edit')
    git(other, 'push', 'origin', 'main')
    task = enqueue(root, content='voice first\nseparator\nlast\n')
    first = GitSync(root, pr_mode=True)
    if push_fails:
        original_git = first._git

        def intermittent_push(*args, **kwargs):
            if args[0] == 'push':
                raise subprocess.CalledProcessError(1, args)
            return original_git(*args, **kwargs)

        monkeypatch.setattr(first, '_git', intermittent_push)
    assert first.run_once()['status'] == ('retry' if push_fails else 'pending')
    assert page.read_text() == 'voice first\nseparator\nphone last\n'
    assert task.exists()
    # Retry from a fresh process, keeping the original outbox digest.
    assert GitSync(root, pr_mode=True).run_once()['status'] == 'pending'
    assert task.exists()
    # A real merge commit, as produced by GitHub's merge method.
    git(other, 'fetch', 'origin', 'sync/zateya')
    git(other, 'merge', '--no-ff', 'FETCH_HEAD', '-m', 'merge verified proposal')
    git(other, 'push', 'origin', 'main')
    assert GitSync(root, pr_mode=True).run_once()['status'] == 'synced'
    assert not task.exists()
    assert page.read_text() == 'voice first\nseparator\nphone last\n'
    # Subsequent voice writes still work.
    next_task = enqueue(root, ident='2', order=2, content='next voice edit\n')
    assert GitSync(root, pr_mode=True).run_once()['status'] == 'pending'
    assert next_task.exists()


@pytest.mark.parametrize("commit", [False, True])
def test_pr_mode_rejects_unqueued_edit_even_after_pending(repo, commit):
    root, remote = repo
    task = enqueue(root)
    assert GitSync(root, pr_mode=True).run_once()['status'] == 'pending'
    (root / 'Затея/ideas/idea.md').write_text('not queued')
    if commit:
        git(root, 'add', '--', 'Затея/ideas/idea.md')
        git(root, 'commit', '-m', 'unqueued manual edit')
    published = git(remote, 'rev-parse', 'refs/heads/sync/zateya')
    assert GitSync(root, pr_mode=True).run_once()['status'] == 'conflict'
    assert task.exists()
    assert git(remote, 'rev-parse', 'refs/heads/sync/zateya') == published


def merge_proposal_and_remove_page(remote, tmp_path, *, rename=False):
    other = tmp_path / 'maintenance'
    git(tmp_path, 'clone', '--branch', 'main', str(remote), str(other))
    git(other, 'config', 'user.name', 'Maintainer')
    git(other, 'config', 'user.email', 'maintainer@example.invalid')
    git(other, 'fetch', 'origin', 'sync/zateya')
    git(other, 'merge', '--no-ff', 'FETCH_HEAD', '-m', 'merge verified proposal')
    if rename:
        git(other, 'mv', 'Затея/ideas/idea.md', 'Затея/ideas/renamed.md')
    else:
        git(other, 'rm', 'Затея/ideas/idea.md')
    git(other, 'commit', '-m', 'maintain delivered page')
    git(other, 'push', 'origin', 'main')
    return other


@pytest.mark.parametrize('rename', [False, True])
def test_pr_mode_acknowledges_delivery_before_later_page_removal(repo, tmp_path, rename):
    root, remote = repo
    task = enqueue(root)
    assert GitSync(root, pr_mode=True).run_once()['status'] == 'pending'
    merge_proposal_and_remove_page(remote, tmp_path, rename=rename)
    assert GitSync(root, pr_mode=True).run_once()['status'] == 'synced'
    assert not task.exists()
    assert not (root / 'Затея/ideas/idea.md').exists()
    assert (root / 'Затея/ideas/renamed.md').exists() == rename
    assert git(root, 'rev-parse', 'HEAD') == git(remote, 'rev-parse', 'main')


@pytest.mark.parametrize('rename', [False, True])
def test_pr_mode_delivered_old_task_does_not_ack_new_edit_to_removed_page(repo, tmp_path, rename):
    root, remote = repo
    old_task = enqueue(root)
    assert GitSync(root, pr_mode=True).run_once()['status'] == 'pending'
    merge_proposal_and_remove_page(remote, tmp_path, rename=rename)
    new_task = enqueue(root, ident='new', order=2, content='new unpublished idea')
    assert GitSync(root, pr_mode=True).run_once()['status'] == 'conflict'
    assert not old_task.exists()
    assert new_task.exists()
    assert (root / 'Затея/ideas/idea.md').read_text() == 'new unpublished idea'


def test_pr_mode_acknowledges_removed_delivered_page_while_new_page_pending(repo, tmp_path):
    root, remote = repo
    old_task = enqueue(root)
    assert GitSync(root, pr_mode=True).run_once()['status'] == 'pending'
    merge_proposal_and_remove_page(remote, tmp_path)
    new_page = root / 'Затея/ideas/new.md'
    new_page.write_text('new queued page')
    new_task = root / 'Затея/.sync/new.json'
    new_task.write_text(json.dumps(dict(id='new', created_ns=2, files={
        'Затея/ideas/new.md': hashlib.sha256(new_page.read_bytes()).hexdigest()})))
    assert GitSync(root, pr_mode=True).run_once()['status'] == 'pending'
    assert not old_task.exists()
    assert new_task.exists()
    assert not (root / 'Затея/ideas/idea.md').exists()
    assert git(remote, 'show', 'refs/heads/sync/zateya:Затея/ideas/new.md') == 'new queued page'



def test_pr_mode_keeps_missing_undelivered_task(repo):
    root, remote = repo
    task = enqueue(root)
    assert GitSync(root, pr_mode=True).run_once()['status'] == 'pending'
    (root / 'Затея/ideas/idea.md').unlink()
    assert GitSync(root, pr_mode=True).run_once()['status'] in ('retry', 'conflict')
    assert task.exists()
    assert git(remote, 'rev-parse', 'main') != git(remote, 'rev-parse', 'sync/zateya')


def test_pr_mode_restarts_after_delivery_ack_before_refresh(repo, tmp_path, monkeypatch):
    root, remote = repo
    task = enqueue(root)
    assert GitSync(root, pr_mode=True).run_once()['status'] == 'pending'
    merge_proposal_and_remove_page(remote, tmp_path)
    interrupted = GitSync(root, pr_mode=True)

    def fail_refresh(**kwargs):
        raise subprocess.CalledProcessError(1, 'merge')

    monkeypatch.setattr(interrupted, '_refresh', fail_refresh)
    assert interrupted.run_once()['status'] == 'retry'
    assert not task.exists()  # delivery was already proven by main ancestry
    assert GitSync(root, pr_mode=True).run_once()['status'] == 'updated'
    assert not (root / 'Затея/ideas/idea.md').exists()


@pytest.mark.parametrize('pr_mode', [False, True])
def test_sync_refuses_unrelated_commit_even_if_reverted(repo, pr_mode):
    root, remote = repo
    main = git(remote, 'rev-parse', 'main')
    (root / 'personal.md').write_text('private draft')
    git(root, 'add', '--', 'personal.md')
    git(root, 'commit', '-m', 'private draft')
    git(root, 'revert', '--no-edit', 'HEAD')
    assert not git(root, 'diff', '--name-only', main, 'HEAD')
    task = enqueue(root)

    assert GitSync(root, pr_mode=pr_mode).run_once()['status'] == 'conflict'
    assert task.exists()
    assert git(remote, 'rev-parse', 'main') == main
    assert not git(remote, 'for-each-ref', '--format=%(refname)', 'refs/heads/sync')


def test_pr_mode_refuses_unpublished_same_page_history_when_new_task_matches_tip(repo):
    root, remote = repo
    first = enqueue(root)
    assert GitSync(root, pr_mode=True).run_once()['status'] == 'pending'
    proposal = git(remote, 'rev-parse', 'sync/zateya')
    (root / 'Затея/ideas/idea.md').write_text('unpublished draft')
    git(root, 'add', '--', 'Затея/ideas/idea.md')
    git(root, 'commit', '-m', 'private draft')
    second = enqueue(root, 'second', 'new publication', 2)

    assert GitSync(root, pr_mode=True).run_once()['status'] == 'conflict'
    assert first.exists()
    assert second.exists()
    assert git(remote, 'rev-parse', 'sync/zateya') == proposal


def test_pr_mode_refuses_merge_that_hides_a_private_branch(repo):
    root, remote = repo
    git(root, 'checkout', '-b', 'private')
    (root / 'personal.md').write_text('private draft')
    git(root, 'add', '--', 'personal.md')
    git(root, 'commit', '-m', 'private draft')
    git(root, 'checkout', 'main')
    git(root, 'merge', '--no-ff', '-s', 'ours', 'private')
    task = enqueue(root)
    assert not git(root, 'diff', '--name-only', 'origin/main', 'HEAD')

    assert GitSync(root, pr_mode=True).run_once()['status'] == 'conflict'
    assert task.exists()
    assert not git(remote, 'for-each-ref', '--format=%(refname)', 'refs/heads/sync')


def test_pr_mode_selects_literal_path_and_keeps_multiple_pending_tasks(repo):
    root, remote = repo
    literal = 'Затея/ideas/draft[1].md'
    matching = 'Затея/ideas/draft1.md'
    (root / 'Затея/ideas').mkdir(parents=True)
    (root / matching).write_text('private draft')
    git(root, 'add', '--', matching)
    first = enqueue(root, relative=literal)
    sync = GitSync(root, pr_mode=True)
    original = sync.run_once()
    assert original['status'] == 'pending'
    assert git(root, 'diff', '--cached', '--name-only') == matching
    assert git(remote, '-c', 'core.quotepath=false', 'diff', '--name-only',
               'main', 'sync/zateya') == literal
    second = enqueue(root, 'second', 'updated publication', 2, relative=literal)
    third = enqueue(root, 'third', 'another publication', 3)

    result = GitSync(root, pr_mode=True).run_once()

    assert result['status'] == 'pending'
    assert result['updates'] == 3
    assert all(task.exists() for task in (first, second, third))
    assert git(root, 'diff', '--cached', '--name-only') == matching
    assert git(remote, 'show', f'sync/zateya:{literal}') == 'updated publication'
    changed = git(remote, '-c', 'core.quotepath=false', 'diff', '--name-only',
                  'main', 'sync/zateya')
    assert set(changed.splitlines()) == {
        literal, 'Затея/ideas/idea.md',
    }
    main = git(remote, 'rev-parse', 'main')
    git(remote, 'update-ref', 'refs/heads/main', original['commit'], main)
    result = GitSync(root, pr_mode=True).run_once()
    assert result['status'] == 'pending'
    assert result['updates'] == 2
    assert not first.exists()
    assert second.exists() and third.exists()
    git(remote, 'update-ref', 'refs/heads/main', result['commit'], original['commit'])
    assert GitSync(root, pr_mode=True).run_once()['status'] == 'synced'
    assert not second.exists() and not third.exists()
