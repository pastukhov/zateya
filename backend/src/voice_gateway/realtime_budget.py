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


def metered_cost(usage, *, text_input=False):
    """Micro-USD for gpt-realtime-2.1, rounded up once. Unknown tokens cost audio rate."""
    if not isinstance(usage, dict):
        return None
    inputs, outputs = usage.get("input_tokens"), usage.get("output_tokens")
    if not all(type(v) is int and v >= 0 for v in (inputs, outputs)):
        return None

    def split(details, total):
        if not isinstance(details, dict):
            return 0, 0
        text, audio = details.get("text_tokens"), details.get("audio_tokens")
        if type(text) is int and type(audio) is int and min(text, audio) >= 0 and text + audio <= total:
            return text, audio
        return 0, 0

    details = usage.get("input_token_details")
    text, audio = split(details, inputs)
    if text_input:
        text, audio = inputs, 0
    out_text, _ = split(usage.get("output_token_details"), outputs)
    cost = inputs * 32 - text * 28 + outputs * 64 - out_text * 40
    if isinstance(details, dict):
        cached = details.get("cached_tokens")
        ct, ca = split(details.get("cached_tokens_details"), inputs)
        if type(cached) is int and ct + ca == cached and ct <= text and ca <= audio:
            cost -= ct * 4 + ca * 32
            cost += (cached * 2 + 4) // 5
    return cost
