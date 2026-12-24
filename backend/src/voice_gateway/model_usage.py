"""Daily provider statistics. No credentials, content or per-user identifiers."""
from contextlib import closing
import logging
import math
from pathlib import Path
import sqlite3
from .postgres import db as storage
import threading

from .knowledge.audit_state import _state_path

logger = logging.getLogger(__name__)
# Serialize short writes from parallel audit workers and voice sessions.
_WRITE_LOCK = threading.Lock()
DEFAULT_PATH = Path("/data/index/model-usage.sqlite")


def _count(value):
    return value if type(value) is int and 0 <= value < 2**63 else None


def _counts(usage):
    data = usage if isinstance(usage, dict) else {}
    inputs = _count(data.get("input_tokens", data.get("prompt_tokens")))
    outputs = _count(data.get("output_tokens", 0 if "prompt_tokens" in data else None))
    seconds = data.get("seconds")
    if type(seconds) not in (int, float) or not 0 <= seconds < math.inf:
        seconds = None
    details = data.get("input_tokens_details", data.get("input_token_details"))
    details = details if isinstance(details, dict) else {}
    out = data.get("output_tokens_details", data.get("output_token_details"))
    out = out if isinstance(out, dict) else {}
    unknown = seconds is None and (inputs is None or outputs is None)
    return (1, int(unknown), inputs or 0, outputs or 0, _count(details.get("cached_tokens")) or 0,
            _count(details.get("audio_tokens")) or 0, _count(out.get("audio_tokens")) or 0, seconds or 0)


class ModelUsage:
    def __init__(self, path=DEFAULT_PATH):
        self.path = path

    def record(self, source, model, usage):
        try:
            with _WRITE_LOCK:
                self._write(source, model, usage)
        except (ValueError, RuntimeError, OSError, sqlite3.Error, OverflowError):
            logger.warning("Model statistics unavailable")

    def _write(self, source, model, usage):
        path = self.path if storage.enabled() else _state_path('/vault', self.path)
        with closing(storage.connect(path, timeout=0.025, isolation_level=None)) as db:
            db.execute("""CREATE TABLE IF NOT EXISTS usage(
                day TEXT, source TEXT, model TEXT, responses INTEGER, unknown INTEGER,
                input_tokens INTEGER, output_tokens INTEGER, cached_tokens INTEGER,
                input_audio_tokens INTEGER, output_audio_tokens INTEGER, seconds REAL,
                PRIMARY KEY(day, source, model))""")
            db.execute("""INSERT INTO usage VALUES(date('now'),?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(day,source,model) DO UPDATE SET
                responses=usage.responses+1, unknown=usage.unknown+excluded.unknown,
                input_tokens=usage.input_tokens+excluded.input_tokens,
                output_tokens=usage.output_tokens+excluded.output_tokens,
                cached_tokens=usage.cached_tokens+excluded.cached_tokens,
                input_audio_tokens=usage.input_audio_tokens+excluded.input_audio_tokens,
                output_audio_tokens=usage.output_audio_tokens+excluded.output_audio_tokens,
                seconds=usage.seconds+excluded.seconds""", (source, model, *_counts(usage)))

    def rows(self):
        if not storage.enabled() and not self.path.exists():
            return []
        path = self.path if storage.enabled() else _state_path('/vault', self.path)
        with closing(storage.connect(path.as_uri() + '?mode=ro', uri=True)) as db:
            db.row_factory = sqlite3.Row
            return [dict(row) for row in db.execute("SELECT * FROM usage ORDER BY day DESC, source, model")]


if __name__ == "__main__":
    import json
    print(json.dumps(ModelUsage().rows()))
