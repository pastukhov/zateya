"""Local background knowledge processing and operational commands."""

import argparse
from contextlib import contextmanager
import fcntl
import json
import os
from pathlib import Path
import signal
import sqlite3
import tempfile
import threading
import time


COUNTERS = ('documents', 'created', 'updated', 'deleted', 'reused',
            'processed', 'pending', 'pairs', 'truncated', 'skipped', 'read_files', 'retained')
RETRY_SECONDS = 30


def _error_code(error):
    # Return bounded diagnostics. Exception text can contain a private path.
    if isinstance(error, PermissionError):
        return 'permissions'
    if isinstance(error, sqlite3.Error):
        return 'database'
    if isinstance(error, OSError):
        return 'storage'
    if isinstance(error, ValueError):
        return 'invalid_index_or_limit'
    return 'processing'


def _delay(data, interval):
    if data['state'] == 'busy' or data.get('pending'):
        return min(2, interval)
    if data['state'] != 'ready':
        return min(RETRY_SECONDS, interval)
    return interval


@contextmanager
def exclusive(state):
    state.mkdir(parents=True, exist_ok=True)
    with (state / 'worker.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


def write_status(state, data):
    with tempfile.NamedTemporaryFile(mode='w', dir=state, delete=False) as output:
        temporary = Path(output.name)
        try:
            json.dump(data, output)
            output.flush()
            os.fsync(output.fileno())
            os.replace(temporary, state / 'worker-status.json')
            directory = os.open(state, os.O_DIRECTORY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
        finally:
            temporary.unlink(missing_ok=True)


def status(state, interval):
    try:
        data = json.loads((state / 'worker-status.json').read_text())
        data['healthy'] = (data['state'] == 'ready' and
                           0 <= time.time() - data['finished_at'] <= interval * 2)
        return data
    except (OSError, ValueError, KeyError, TypeError):
        return {'state': 'unknown', 'healthy': False}


def once(vault, state, interval):
    from .worker_analysis import process

    with exclusive(state):
        started = time.time()
        data = {'state': 'running', 'healthy': False, 'started_at': started}
        write_status(state, data)
        try:
            if not (vault / 'Затея').is_dir():
                data['state'] = 'waiting'
            else:
                counters = process(vault, state)
                data.update({key: counters[key] for key in COUNTERS if key in counters
                             and type(counters[key]) in (int, bool)})
                data['state'] = 'ready'
        except Exception as exc:
            data.update(state='error', reason=_error_code(exc.__cause__ or exc))
        data['finished_at'] = time.time()
        data['healthy'] = data['state'] == 'ready'
        write_status(state, data)
        return data


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('command', choices=('run', 'once', 'status', 'health', 'review', 'shortlist'), nargs='?', default='run')
    parser.add_argument('--vault', type=Path, default=Path('/vault'))
    parser.add_argument('--state', type=Path, default=Path('/data/index'))
    parser.add_argument('--interval', type=int, default=300)
    parser.add_argument('--limit', type=int)
    parser.add_argument('--counts-only', action='store_true', help='omit candidates from shortlist')

    args = parser.parse_args(argv)
    if args.counts_only and args.command != 'shortlist':
        parser.error('--counts-only requires shortlist')
    if args.limit is None:
        args.limit = 5 if args.command == 'shortlist' else 10
    if args.interval <= 0 or args.limit <= 0:
        parser.error('interval and limit must be positive')

    if args.state.resolve().is_relative_to(args.vault.resolve()):
        parser.error('worker state must be outside the vault')
    if args.command in ('status', 'health'):
        data = status(args.state, args.interval)
        print(json.dumps(data))
        return int(args.command == 'health' and not data['healthy'])
    if args.command in ('review', 'shortlist'):
        try:
            from .worker_analysis import review, shortlist

            with exclusive(args.state):
                select = shortlist if args.command == 'shortlist' else review
                report = select(args.vault, args.state, args.limit)
                if args.counts_only:
                    del report['candidates']
                print(json.dumps(report, ensure_ascii=False))
            return 0
        except BlockingIOError:
            print(json.dumps({'state': 'busy'}))
            return 1
        except Exception as exc:
            print(json.dumps({'state': 'error', 'reason': _error_code(exc)}))
            return 1

    stopping = threading.Event()
    if args.command == 'run':
        signal.signal(signal.SIGTERM, lambda *_: stopping.set())
        signal.signal(signal.SIGINT, lambda *_: stopping.set())
    while not stopping.is_set():
        try:
            data = once(args.vault, args.state, args.interval)
        except BlockingIOError:
            data = {'state': 'busy', 'healthy': False}
        except Exception as exc:
            data = {'state': 'error', 'healthy': False, 'reason': _error_code(exc)}
        print(json.dumps(data), flush=True)
        if args.command == 'once':
            return int(not data['healthy'])
        stopping.wait(_delay(data, args.interval))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
