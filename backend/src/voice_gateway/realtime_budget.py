"""Open only the existing audit ledger with the historical imports."""
from contextlib import closing
from pathlib import Path
import sqlite3

def shared_budget(path):
    if path is None:
        raise ValueError('Existing shared budget required')
    path = Path(path).absolute()
    if path.name != 'semantic.sqlite' or not path.is_file() or path.resolve() != path:
        raise ValueError('Existing shared budget required')
    from backend.src.voice_gateway.knowledge.audit_budget import Budget, _APPLICATION_ID
    try:
        with closing(sqlite3.connect(path.as_uri() + '?mode=ro', uri=True)) as db:
            if db.execute('PRAGMA application_id').fetchone()[0] != _APPLICATION_ID:
                raise ValueError
            # A freshly initialized audit ledger cannot stand in for shared accounting.
            imports = {row[0] for row in db.execute('SELECT source FROM audit_imports')}
            if not {'17419889297', '17420819763'} <= imports:
                raise ValueError
    except (sqlite3.Error, ValueError):
        raise ValueError('Existing shared budget required') from None
    return Budget(Path('/vault'), path, 100_000_000, None)
