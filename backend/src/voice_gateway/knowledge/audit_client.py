"""Persistent, bounded paid knowledge audit client."""
from concurrent.futures import Future
from decimal import Decimal
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
from threading import RLock

import httpx

from .audit_budget import Budget, cost_micro_usd
from .audit_openai import _URL, _unique_object, _usage

_MODELS = {
    'gpt-5.4-mini': (Decimal('0.75'), Decimal('4.5'), 8192),
    'gpt-5.4': (Decimal('2.5'), Decimal('15'), 2048),
}
_HISTORIC = {'17419889297': 3482, '17420819763': 173669}


def _canonical(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(',', ':'), allow_nan=False)


class Client:
    def __init__(self, vault, state, key, transport=None):
        self.vault, self.state, self.key = Path(vault), Path(state), key
        self.transport = transport
        self.lock = RLock()
        self.pending = {}
        self.requests = self.cached = self.estimated = self.unknown = 0
        self.stop = None
        self.budget = self.http = self.file = None

    def __enter__(self):
        if not isinstance(self.key, str) or not re.fullmatch(r'[!-~]+', self.key):
            raise ValueError('missing_audit_key')
        if self.state.resolve() != self.state.absolute() or self.state.resolve().is_relative_to(self.vault.resolve()):
            raise ValueError('invalid_state')
        try:
            self.file = os.open(self.state / 'semantic.lock', os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW, 0o600)
            fcntl.flock(self.file, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.budget = Budget(self.vault, self.state / 'semantic.sqlite', 100_000_000, None)
            with self.budget._transaction():
                db = self.budget.db
                db.execute('CREATE TABLE IF NOT EXISTS audit_imports (source TEXT PRIMARY KEY)')
                db.execute('CREATE TABLE IF NOT EXISTS audit_cache (key TEXT PRIMARY KEY, result TEXT NOT NULL)')
                for source, amount in _HISTORIC.items():
                    cursor = db.execute('INSERT OR IGNORE INTO audit_imports VALUES (?)', (source,))
                    if cursor.rowcount:
                        db.execute('INSERT INTO charges (reserved, actual) VALUES (?, ?)', (amount, amount))
            self.http = httpx.Client(transport=self.transport, follow_redirects=False, trust_env=False, timeout=120)
            return self
        except (OSError, sqlite3.Error, ValueError):
            self.__exit__()
            raise ValueError('audit_state_unavailable') from None

    def __exit__(self, *_):
        if self.http is not None:
            self.http.close()
        if self.budget is not None:
            self.budget.close()
        if self.file is not None:
            os.close(self.file)
            self.file = None

    def snapshot(self):
        with self.lock:
            return dict(requests=self.requests, cached=self.cached, estimated_micro_usd=self.estimated,
                        unknown_usage_requests=self.unknown, budget=self.budget.snapshot())

    def call(self, stage, model, instructions, data, schema, validate):
        if model not in _MODELS:
            raise ValueError('unsupported_model')
        identity = hashlib.sha256(_canonical([stage, model, instructions, schema, data]).encode()).hexdigest()
        with self.lock:
            if self.stop:
                raise ValueError(self.stop)
            row = self.budget.db.execute('SELECT result FROM audit_cache WHERE key=?', (identity,)).fetchone()
            if row:
                result = json.loads(row[0])
                try:
                    validate(result)
                except ValueError:
                    self.stop = 'invalid_cached_response'
                    raise ValueError(self.stop) from None
                self.cached += 1
                return result
            future = self.pending.get(identity)
            leader = future is None
            if leader:
                future = self.pending[identity] = Future()
        if not leader:
            result = json.loads(future.result())
            try:
                validate(result)
            except ValueError:
                with self.lock:
                    self.stop = 'invalid_cached_response'
                raise ValueError(self.stop) from None
            with self.lock:
                self.cached += 1
            return result
        try:
            result = self._request(model, instructions, data, schema, validate, identity)
            future.set_result(_canonical(result))
            return result
        except Exception as exc:
            with self.lock:
                self.stop = str(exc) if isinstance(exc, ValueError) else 'audit_state_unavailable'
            future.set_exception(ValueError(self.stop))
            raise ValueError(self.stop) from None
        finally:
            with self.lock:
                del self.pending[identity]

    def _request(self, model, instructions, data, schema, validate, identity):
        input_rate, output_rate, maximum = _MODELS[model]
        body = _canonical(dict(model=model, store=False, service_tier='default',
            instructions=instructions, input=_canonical(data), max_output_tokens=maximum,
            reasoning={'effort': 'low'},
            text={'format': {'type': 'json_schema', 'name': 'knowledge_audit', 'strict': True, 'schema': schema}})).encode()
        reserved = cost_micro_usd(len(body) + 4096, maximum, input_rate, output_rate)
        with self.lock:
            if self.stop:
                raise ValueError(self.stop)
            reservation, stop = self.budget.reserve(reserved)
            if stop:
                raise ValueError(stop)
            self.requests += 1
            self.unknown += 1
        try:
            response = self.http.post(_URL, content=body, headers={
                'Authorization': f'Bearer {self.key}', 'Content-Type': 'application/json'})
            response.raise_for_status()
            payload = response.json(object_pairs_hook=_unique_object)
        except (httpx.HTTPError, ValueError, RecursionError):
            raise ValueError('request_failed') from None
        usage = _usage(payload, maximum) if isinstance(payload, dict) else None
        if usage is None or payload.get('service_tier', 'default') != 'default':
            raise ValueError('usage_unknown')
        actual = cost_micro_usd(*usage, input_rate, output_rate)
        with self.lock:
            self.budget.settle(reservation, actual)
            self.estimated += actual
            self.unknown -= 1
        if actual > reserved:
            raise ValueError('estimate_exceeded')
        if payload.get('status') != 'completed':
            raise ValueError('incomplete_response')
        try:
            messages = [item for item in payload['output'] if item['type'] != 'reasoning']
            message, = messages
            if (message['type'], message['role'], message['status']) != ('message', 'assistant', 'completed'):
                raise ValueError
            content, = message['content']
            if content['type'] != 'output_text':
                raise ValueError
            result = json.loads(content['text'], object_pairs_hook=_unique_object)
            if not isinstance(result, dict):
                raise ValueError
            validate(result)
            serialized = _canonical(result)
        except (ValueError, KeyError, TypeError, RecursionError):
            raise ValueError('invalid_response') from None
        with self.lock:
            with self.budget._transaction():
                self.budget.db.execute('INSERT INTO audit_cache VALUES (?, ?)', (identity, serialized))
        return result
