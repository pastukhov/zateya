"""Publish shadow review status from trusted main, never execute a PR checkout."""
import datetime
import json
import os
import re
import subprocess

REPO = 'pastukhov/zateya'
REPO_ID = 1388187895
CI_ID = 445894085
BOT = 199175422
CONTEXT = 'Codex review (trusted)'
HEADER = '<!-- codex-pull-request-review-summary -->'
PREFIX = '<!-- codex-review-state:v1 '
REQUIRED_JOBS = {'Gateway tests'}


def same_repo(value):
    return isinstance(value, dict) and value.get('id') == REPO_ID


def valid_sha(value):
    return isinstance(value, str) and re.fullmatch(r'[0-9a-f]{40}', value) is not None


def eligible_pr(pr):
    return (pr.get('state') == 'open' and type(pr.get('number')) is int
            and same_repo(pr['head'].get('repo')) and same_repo(pr['base'].get('repo'))
            and pr['base'].get('ref') == 'main' and valid_sha(pr['head'].get('sha')))


def base_current(pr, main, comparison):
    return (eligible_pr(pr) and valid_sha(main) and pr['base'].get('sha') == main
            and comparison.get('behind_by') == 0
            and comparison.get('merge_base_commit', {}).get('sha') == main)


def latest_run(pr, runs):
    # Query is exact CI workflow + head. Do not ignore a newer failed or running attempt.
    candidates = [r for r in runs if r.get('head_sha') == pr['head']['sha']]
    if not candidates or any(type(r.get(k)) is not int for r in candidates
                             for k in ('id', 'run_number', 'run_attempt')):
        return None
    ordered = sorted(candidates, key=lambda r: (r['run_number'], r['run_attempt']), reverse=True)
    if len(ordered) > 1 and (ordered[0]['run_number'], ordered[0]['run_attempt']) == (
            ordered[1]['run_number'], ordered[1]['run_attempt']):
        return None
    return ordered[0]


def exact_ci(pr, main, runs, jobs):
    run = latest_run(pr, runs)
    if not run or not eligible_pr(pr) or pr['base'].get('sha') != main:
        return False
    if (run.get('workflow_id') != CI_ID or run.get('event') != 'pull_request'
            or run.get('head_branch') != pr['head']['ref']
            or not same_repo(run.get('head_repository')) or not same_repo(run.get('repository'))
            or run.get('status') != 'completed' or run.get('conclusion') != 'success'):
        return False
    assoc = run.get('pull_requests') or []
    if len(assoc) != 1:
        return False
    item = assoc[0]
    if (item.get('id') != pr['id'] or item.get('number') != pr['number']
            or item.get('head', {}).get('sha') != pr['head']['sha']
            or item.get('head', {}).get('ref') != pr['head']['ref']
            or not same_repo(item.get('head', {}).get('repo'))
            or item.get('base', {}).get('sha') != main or item.get('base', {}).get('ref') != 'main'
            or not same_repo(item.get('base', {}).get('repo'))):
        return False
    return (len(jobs) == len(REQUIRED_JOBS) and {j.get('name') for j in jobs} == REQUIRED_JOBS
            and all(j.get('status') == 'completed' and j.get('conclusion') == 'success' for j in jobs))


def review_clean(comments, threads, head):
    summaries = []
    for comment in comments:
        user = comment.get('user') or {}
        if user.get('id') != BOT or user.get('type') != 'Bot':
            continue
        lines = (comment.get('body') or '').splitlines()
        if not lines or lines[0] != HEADER:
            continue
        if len(lines) < 2 or not lines[1].startswith(PREFIX) or not lines[1].endswith(' -->'):
            return False
        try:
            state = json.loads(lines[1][len(PREFIX):-4])['code_review']
            time = datetime.datetime.fromisoformat(comment['updated_at'].replace('Z', '+00:00'))
            if time.utcoffset() is None or not isinstance(state, dict):
                return False
        except (KeyError, ValueError, TypeError, AttributeError):
            return False
        summaries.append((time, state))
    if not summaries:
        return False
    latest = max(t for t, _ in summaries)
    states = [state for t, state in summaries if t == latest]
    return (len(states) == 1 and states[0].get('commit_sha') == head
            and states[0].get('status') == 'completed'
            and states[0].get('has_any_findings') is False
            and states[0].get('has_unresolved_findings') is False
            and all(t.get('isResolved') is True for t in threads))


class Api:
    def __init__(self, run_id):
        self.run_id = run_id

    @staticmethod
    def get(endpoint):
        return json.loads(subprocess.check_output(['gh', 'api', endpoint], timeout=30))

    @staticmethod
    def pages(endpoint, key=None):
        stream = subprocess.check_output(
            ['gh', 'api', '--paginate', endpoint], timeout=60).decode()
        decoder, pages = json.JSONDecoder(), []
        while stream := stream.lstrip():
            page, end = decoder.raw_decode(stream)
            pages.append(page)
            stream = stream[end:]
        if not pages:
            raise ValueError('Missing API page')
        return [item for page in pages for item in (page[key] if key else page)]

    def main(self):
        return self.get(f'repos/{REPO}/git/ref/heads/main')['object']['sha']

    def pulls(self):
        return self.pages(f'repos/{REPO}/pulls?state=open&base=main&per_page=100')

    def pull(self, number):
        return self.get(f'repos/{REPO}/pulls/{number}')

    def compare(self, base, head):
        return self.get(f'repos/{REPO}/compare/{base}...{head}?per_page=1')

    def runs(self, head):
        return self.pages(f'repos/{REPO}/actions/workflows/{CI_ID}/runs?head_sha={head}&per_page=100',
                          'workflow_runs')

    def jobs(self, run):
        return self.pages(f'repos/{REPO}/actions/runs/{run["id"]}/attempts/{run["run_attempt"]}/jobs?per_page=100',
                          'jobs')

    def review(self, number):
        comments = self.pages(f'repos/{REPO}/issues/{number}/comments?per_page=100')
        query = ('query($number:Int!,$cursor:String){repository(owner:"pastukhov",name:"zateya")'
                 '{pullRequest(number:$number){reviewThreads(first:100,after:$cursor)'
                 '{nodes{isResolved}pageInfo{hasNextPage endCursor}}}}}')
        threads, cursor = [], None
        while True:
            args = ['gh', 'api', 'graphql', '-f', 'query=' + query, '-F', f'number={number}']
            if cursor is not None:
                args += ['-f', f'cursor={cursor}']
            result = json.loads(subprocess.check_output(args, timeout=30))
            if result.get('errors'):
                raise ValueError('Review thread query failed')
            page = result['data']['repository']['pullRequest']['reviewThreads']
            threads.extend(page['nodes'])
            info = page['pageInfo']
            if not info['hasNextPage']:
                return comments, threads
            if not info.get('endCursor') or info['endCursor'] == cursor:
                raise ValueError('Invalid review thread cursor')
            cursor = info['endCursor']

    def publish(self, sha, state, description):
        status = self.get(f'repos/{REPO}/commits/{sha}/status')
        current = [s for s in status['statuses'] if s.get('context') == CONTEXT]
        if current and current[0].get('state') == state and current[0].get('description') == description:
            # Repo's strict rule will bind the eventual context to GitHub Actions.
            # A matching state from another principal cannot be reused.
            if (current[0].get('creator') or {}).get('login') == 'github-actions[bot]':
                return
        subprocess.check_output(['gh', 'api', f'repos/{REPO}/statuses/{sha}', '-f', f'state={state}',
            '-f', f'context={CONTEXT}', '-f', f'description={description}', '-f',
            f'target_url=https://github.com/{REPO}/actions/runs/{self.run_id}'], timeout=30)


def evidence(api, pr, main):
    if not base_current(pr, main, api.compare(main, pr['head']['sha'])):
        return 'failure', 'Main advanced; exact-base CI required'
    runs = api.runs(pr['head']['sha'])
    run = latest_run(pr, runs)
    if not run or not exact_ci(pr, main, runs, api.jobs(run)):
        return 'failure', 'Exact-base Gateway CI required'
    comments, threads = api.review(pr['number'])
    if not review_clean(comments, threads, pr['head']['sha']):
        return 'failure', 'Latest clean exact Codex review required'
    return 'success', f'Exact Gateway CI {run["id"]} attempt {run["run_attempt"]}; Codex clean'


def reconcile(api, trusted_main):
    if not valid_sha(trusted_main) or api.main() != trusted_main:
        return
    for listed in api.pulls():
        pr = api.pull(listed['number'])
        if not eligible_pr(pr):
            continue
        head = pr['head']['sha']
        try:
            state, description = evidence(api, pr, trusted_main)
            if api.main() != trusted_main:
                return
            fresh = api.pull(pr['number'])
            if not eligible_pr(fresh) or fresh['head']['sha'] != head:
                continue
            # Re-read authoritative CI, latest summary/threads and base before any green.
            state, description = evidence(api, fresh, trusted_main)
        except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
            state, description = 'failure', 'Unable to verify current CI and review evidence'
        if api.main() != trusted_main:
            return
        final = api.pull(pr['number'])
        if not eligible_pr(final) or final['head']['sha'] != head:
            continue
        if state == 'success' and final['base']['sha'] != trusted_main:
            state, description = 'failure', 'Main advanced; exact-base CI required'
        api.publish(head, state, description)


if __name__ == '__main__':
    if os.environ.get('GITHUB_REPOSITORY') != REPO or os.environ.get('GITHUB_REF') != 'refs/heads/main':
        raise SystemExit('Only trusted main can publish this status')
    reconcile(Api(os.environ['GITHUB_RUN_ID']), os.environ['GITHUB_SHA'])
