import copy
import json
from pathlib import Path
import runpy

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
BASE, HEAD, OLD = 'a'*40, 'b'*40, 'c'*40
RID, WID = 1388187895, 445894085
REPO = {'id': RID}
PR = {'number': 7, 'id': 42, 'state': 'open', 'draft': False,
      'base': {'sha': BASE, 'ref': 'main', 'repo': REPO},
      'head': {'sha': HEAD, 'ref': 'feature', 'repo': REPO}}
RUN = {'id': 10, 'run_number': 10, 'run_attempt': 1, 'event': 'pull_request',
       'workflow_id': WID, 'head_sha': HEAD, 'head_branch': 'feature',
       'head_repository': REPO, 'repository': REPO,
       'status': 'completed', 'conclusion': 'success',
       'pull_requests': [dict(PR)]}
JOB = {'name': 'Gateway tests', 'status': 'completed', 'conclusion': 'success'}


def gate():
    return runpy.run_path(str(ROOT / 'deploy/github/trusted_review_gate.py'))


def comment(sha=HEAD, updated_at='2026-12-28T19:00:00Z', **kwargs):
    state = dict(commit_sha=sha, status='completed', has_any_findings=False, has_unresolved_findings=False)
    state.update(kwargs)
    return {'user': {'id': 199175422, 'type': 'Bot'}, 'updated_at': updated_at,
            'body': '<!-- codex-pull-request-review-summary -->\n<!-- codex-review-state:v1 '
            + json.dumps({'code_review': state}) + ' -->'}


def test_exact_ci_requires_authoritative_run_and_all_jobs():
    validate = gate()['exact_ci']
    assert validate(PR, BASE, [RUN], [JOB])
    for key, bad in [('workflow_id', 99), ('event', 'workflow_dispatch'), ('head_sha', OLD),
                     ('head_repository', {'id': 1}), ('conclusion', 'failure'), ('pull_requests', [])]:
        assert not validate(PR, BASE, [dict(RUN, **{key: bad})], [JOB])
    assert not validate(PR, BASE, [RUN], [])
    assert not validate(PR, BASE, [RUN], [dict(JOB, conclusion='skipped')])
    newer = dict(RUN, run_number=11, id=11, status='in_progress', conclusion=None)
    assert not validate(PR, BASE, [RUN, newer], [JOB])
    newer_attempt = dict(RUN, run_attempt=2, status='in_progress', conclusion=None)
    assert not validate(PR, BASE, [RUN, newer_attempt], [JOB])
    stale = copy.deepcopy(RUN)
    stale['pull_requests'][0]['base']['sha'] = OLD
    assert not validate(PR, BASE, [stale], [JOB])


def test_latest_genuine_clean_summary_and_threads():
    review = gate()['review_clean']
    assert review([comment()], [], HEAD)
    assert not review([comment()], [{'isResolved': False}], HEAD)
    assert not review([comment(has_any_findings=True)], [], HEAD)
    assert not review([comment(has_unresolved_findings=True)], [], HEAD)
    assert not review([comment(), comment(updated_at='2026-12-28T20:00:00Z', status='running')], [], HEAD)
    assert not review([comment(), comment(sha=OLD, updated_at='2026-12-28T20:00:00Z')], [], HEAD)
    assert not review([comment(), comment(has_any_findings=True)], [], HEAD)
    assert not review([dict(comment(), user={'id': 1, 'type': 'Bot'})], [], HEAD)
    assert not review([dict(comment(), updated_at=None)], [], HEAD)


def test_authoritative_main_and_stale_pr_base_invalidation():
    valid = gate()['base_current']
    compare = {'behind_by': 0, 'merge_base_commit': {'sha': BASE}}
    assert valid(PR, BASE, compare)
    assert not valid(PR, OLD, compare)
    assert not valid(PR, BASE, dict(compare, behind_by=1))
    assert not valid(PR, BASE, dict(compare, merge_base_commit={'sha': OLD}))


def test_reconcile_rereads_before_native_success_and_invalidates():
    g = gate()
    class Api:
        def __init__(self):
            self.pr = copy.deepcopy(PR)
            self.main_sha = BASE
            self.results = [([comment()], []), ([comment()], [])]
            self.statuses = []
        def main(self): return self.main_sha
        def pulls(self): return [self.pr]
        def pull(self, number): return self.pr
        def compare(self, base, head): return {'behind_by': 0, 'merge_base_commit': {'sha': base}}
        def runs(self, head): return [RUN]
        def jobs(self, run): return [JOB]
        def review(self, number): return self.results.pop(0)
        def publish(self, sha, state, description): self.statuses.append((sha,state,description))
    api = Api(); g['reconcile'](api, BASE)
    assert api.statuses[-1][0:2] == (HEAD, 'success')
    api = Api(); api.results[-1] = ([comment(status='running')], [])
    g['reconcile'](api, BASE)
    assert api.statuses[-1][0:2] == (HEAD, 'failure')
    api = Api(); api.pr['base']['sha'] = OLD
    g['reconcile'](api, BASE)
    assert api.statuses[-1] == (HEAD, 'failure', 'Main advanced; exact-base CI required')
    api = Api(); api.main_sha = OLD
    g['reconcile'](api, BASE)
    assert not api.statuses
    api = Api(); api.pr['head']['repo'] = {'id': 5}
    g['reconcile'](api, BASE)
    assert not api.statuses
    api = Api(); old_read = api.review
    def move_head(number):
        result = old_read(number)
        api.pr['head']['sha'] = OLD
        return result
    api.review = move_head
    g['reconcile'](api, BASE)
    assert not api.statuses
    api = Api(); runs = iter([[RUN], [dict(RUN, status='in_progress', conclusion=None)]])
    api.runs = lambda head: next(runs)
    g['reconcile'](api, BASE)
    assert api.statuses[-1][0:2] == (HEAD, 'failure')


def test_shadow_workflow_trusted_only_no_old_gate_switch():
    workflow = yaml.safe_load((ROOT/'.github/workflows/trusted-review.yml').read_text())
    events = workflow[True]
    assert set(events) == {'workflow_run','issue_comment','push','schedule'}
    assert events['workflow_run']['workflows'] == ['Gateway CI']
    job = workflow['jobs']['trusted-review']
    assert job['permissions'] == {'contents':'read','actions':'read','pull-requests':'read','issues':'read','statuses':'write'}
    checkout = job['steps'][0]['with']
    assert checkout['ref'] == '${{ github.sha }}' and checkout['persist-credentials'] is False
    assert 'pull_request_target' not in str(workflow) and 'secrets.' not in str(workflow)
    old = yaml.safe_load((ROOT/'.github/workflows/review.yml').read_text())
    assert old['jobs']['review']['name'] == 'Codex review'


def test_pagination_works_with_gh_json_stream(monkeypatch):
    g = gate()
    def fetch(args, **kwargs):
        assert '--paginate' in args and '--slurp' not in args
        return b'{"workflow_runs":[{"id":1}]}\n{"workflow_runs":[{"id":2}]}'
    monkeypatch.setattr(g['subprocess'], 'check_output', fetch)
    assert g['Api'].pages('endpoint', 'workflow_runs') == [{'id':1}, {'id':2}]
