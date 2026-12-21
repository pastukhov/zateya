from pathlib import PurePosixPath

import pytest

from .audit import audit
from .audit_fixtures import DATASETS


@pytest.mark.parametrize('name', ['workshop', 'fieldwork'])
def test_positive_datasets_have_independent_ground_truth(name):
    dataset = DATASETS[name]
    notes = dataset['notes']
    conflicts = {frozenset(pair) for pair in dataset['conflicts']}
    changed = {frozenset(pair) for pair in dataset['changed']}
    assert len(notes) == 46
    assert len(conflicts) == len(dataset['conflicts']) == 5
    assert len(changed) == len(dataset['changed']) == 2
    assert conflicts.isdisjoint(changed)
    assert frozenset(dataset['implicit']) in conflicts
    for pair in conflicts | changed:
        assert len(pair) == 2
        assert pair <= notes.keys()


def test_control_has_no_labelled_conflicts_or_revisions():
    control = DATASETS['control']
    assert len(control['notes']) >= 2
    assert control['conflicts'] == ()
    assert control['changed'] == ()
    assert control['implicit'] is None


def test_vaults_use_distinct_fictional_notes():
    texts = []
    for dataset in DATASETS.values():
        for name, body in dataset['notes'].items():
            path = PurePosixPath(name)
            assert path.name == name and path.suffix == '.md'
            assert body.strip()
            texts.append(body)
    assert len(texts) == len(set(texts))


@pytest.mark.parametrize('name', list(DATASETS))
def test_fixture_notes_are_scannable_without_annotations(name, tmp_path):
    scope = tmp_path / 'notes'
    scope.mkdir()
    notes = DATASETS[name]['notes']
    for filename, body in notes.items():
        (scope / filename).write_text(body, encoding='utf-8')
    report = audit(tmp_path, 'notes', max_pairs=20)
    assert report['coverage']['read_files'] == len(notes)
    assert report['coverage']['skipped_files'] == 0
    assert 0 < len(report['candidates']) <= 20
    for pair in report['candidates']:
        for page in pair:
            assert page['content'] in notes[PurePosixPath(page['path']).name]
