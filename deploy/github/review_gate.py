"""Check the Codex app's PR summary for this exact revision, without posting."""
import json
import os
import subprocess
import time

BOT = 199175422  # chatgpt-codex-connector[bot]
HEADER = '<!-- codex-pull-request-review-summary -->'
PREFIX = '<!-- codex-review-state:v1 '


def status(comments, sha):
    summaries = []
    for comment in comments:
        user = comment.get('user') or {}
        if user.get('id') != BOT or user.get('type') != 'Bot':
            continue
        lines = (comment.get('body') or '').splitlines()
        if not lines or lines[0] != HEADER:
            continue
        if len(lines) < 2 or not lines[1].startswith(PREFIX) or not lines[1].endswith(' -->'):
            return 'blocked'
        try:
            state = json.loads(lines[1][len(PREFIX):-4])['code_review']
        except (KeyError, ValueError, TypeError):
            return 'blocked'
        if not isinstance(state, dict):
            return 'blocked'
        if state.get('commit_sha') == sha:
            summaries.append(state)
    if not summaries:
        return 'waiting'
    if len(summaries) != 1:
        return 'blocked'
    review, = summaries
    if review.get('status') in ('failed', 'cancelled', 'canceled', 'error'):
        return 'blocked'
    if review.get('status') != 'completed':
        return 'waiting'
    return 'passed' if review.get('has_unresolved_findings') is False else 'blocked'


def wait(repo, number, sha, attempts=60):
    endpoint = f'repos/{repo}/issues/{number}/comments?per_page=100'
    print(f'Waiting for Codex on PR #{number}, revision {sha}', flush=True)
    for _ in range(attempts):
        try:
            pages = json.loads(subprocess.check_output(
                ['gh', 'api', '--paginate', '--slurp', endpoint], timeout=30))
            result = status((item for page in pages for item in page), sha)
        except (OSError, subprocess.SubprocessError, ValueError):
            print('Unable to read review, retrying.', flush=True)
        else:
            if result == 'passed':
                print('Codex review completed without unresolved findings.')
                return 0
            if result == 'blocked':
                print('::error::Check Codex findings, review status and summary format.')
                return 1
        time.sleep(15)
    print('::error::No completed Codex review for this revision. Request @codex review on the PR.')
    return 1


if __name__ == '__main__':
    raise SystemExit(wait(os.environ['GITHUB_REPOSITORY'], int(os.environ['PR_NUMBER']),
                          os.environ['PR_HEAD']))
