import json
import sqlite3

import pytest

from .question_review import run


def test_private_review(tmp_path):
    vault = tmp_path / 'vault'
    folder = vault / 'Затея/ideas'
    folder.mkdir(parents=True)
    citations = []
    for name in ['a', 'b']:
        path = folder / (name + '.md')
        path.write_text(name)
        citations.append(dict(path=str(path.relative_to(vault)), quote=name))
    db = sqlite3.connect(tmp_path / 'semantic.sqlite')
    db.execute('create table audit_decisions(id integer primary key, record text)')
    db.execute('insert into audit_decisions(record) values (?)',
               (json.dumps(dict(citations=citations, classification='conflict')),))
    db.commit()
    assert run(tmp_path, vault, []) == {'open': 1}
    export = tmp_path / 'questions.json'
    assert export.stat().st_mode & 0o077 == 0
    key = json.loads(export.read_text())['questions'][0]['id']
    change = dict(id=key, status='resolved', reason='verified')
    with pytest.raises(ValueError):
        run(tmp_path, vault, [change, dict(change, id='invalid')])
    assert run(tmp_path, vault, []) == {'open': 1}
    path.write_text('other')
    assert run(tmp_path, vault, []) == {'obsolete': 1}
    path.write_text('b')
    assert run(tmp_path, vault, [change]) == {'resolved': 1}
    assert run(tmp_path, vault, []) == {'resolved': 1}
    assert not json.loads(export.read_text())['questions']
    db.close()
