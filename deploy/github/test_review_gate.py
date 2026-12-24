import json
from pathlib import Path
import runpy


gate = runpy.run_path(str(Path(__file__).with_name('review_gate.py')))
SHA = 'a' * 40


def comment(**changes):
    state = dict(commit_sha=SHA, status='completed', has_unresolved_findings=False)
    state.update(changes)
    return dict(user=dict(id=199175422, type='Bot'), body=(
        '<!-- codex-pull-request-review-summary -->\n<!-- codex-review-state:v1 '
        + json.dumps(dict(code_review=state)) + ' -->\nSummary'))


def test_only_trusted_current_completed_clean_reviews_pass():
    status = gate['status']
    assert status([], SHA) == 'waiting'
    assert status([comment()], SHA) == 'passed'
    assert status([comment(commit_sha='b'*40)], SHA) == 'waiting'
    assert status([comment(status='running')], SHA) == 'waiting'
    assert status([comment(status='failed')], SHA) == 'blocked'
    for value in (True, None, 'false', 0):
        assert status([comment(has_unresolved_findings=value)], SHA) == 'blocked'
    fake = dict(comment(), user=dict(id=1, type='Bot'))
    assert status([fake], SHA) == 'waiting'
    assert status([dict(comment(), body='<!-- codex-pull-request-review-summary -->')], SHA) != 'passed'
    assert status([comment(), comment(has_unresolved_findings=True)], SHA) != 'passed'


def test_pagination_and_transient_errors(monkeypatch):
    calls = iter([OSError(), json.dumps([[{}], [comment()]])])
    def fetch(args, **kwargs):
        assert '--paginate' in args and '--slurp' in args
        value = next(calls)
        if isinstance(value, Exception):
            raise value
        return value
    monkeypatch.setattr(gate['subprocess'], 'check_output', fetch)
    monkeypatch.setattr(gate['time'], 'sleep', lambda _: None)
    assert gate['wait']('repo', 1, SHA, attempts=2) == 0
    assert gate['wait']('repo', 1, SHA, attempts=0) == 1
