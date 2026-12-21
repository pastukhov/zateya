import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from . import worker


class WorkerTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.vault = self.root / 'vault'
        self.state = self.root / 'state'
        self.analysis = SimpleNamespace(process=lambda *args: {'documents': 2})
        module = f'{worker.__package__}.worker_analysis'
        patcher = patch.dict(sys.modules, {module: self.analysis})
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_wait_ready_and_stale(self):
        self.assertEqual(worker.once(self.vault, self.state, 10)['state'], 'waiting')
        self.assertFalse(worker.status(self.state, 10)['healthy'])
        (self.vault / 'Затея').mkdir(parents=True)
        data = worker.once(self.vault, self.state, 10)
        self.assertEqual(data['documents'], 2)
        self.assertTrue(worker.status(self.state, 10)['healthy'])
        with patch.object(worker.time, 'time', return_value=data['finished_at'] + 21):
            self.assertFalse(worker.status(self.state, 10)['healthy'])

    def test_failure_privacy_and_retry(self):
        (self.vault / 'Затея').mkdir(parents=True)
        with patch.object(self.analysis, 'process', side_effect=ValueError('private note')):
            data = worker.once(self.vault, self.state, 10)
            self.assertEqual(data['state'], 'error')
            self.assertNotIn('private note', json.dumps(data))
        self.assertTrue(worker.once(self.vault, self.state, 10)['healthy'])

    def test_exclusive_lock(self):
        with worker.exclusive(self.state):
            with self.assertRaises(BlockingIOError):
                worker.once(self.vault, self.state, 10)

    def test_short_delay_for_backlog_and_retry(self):
        self.assertEqual(worker._delay({'state': 'ready', 'pending': 2}, 300), 2)
        self.assertEqual(worker._delay({'state': 'ready', 'pending': 0}, 300), 300)
        self.assertEqual(worker._delay({'state': 'error'}, 300), 30)
        self.assertEqual(worker._delay({'state': 'busy'}, 300), 2)

    def test_command_never_creates_worker_state_inside_vault(self):
        with self.assertRaises(SystemExit):
            worker.main(['once', '--vault', str(self.vault), '--state', str(self.vault / 'tmp')])
        self.assertFalse(self.vault.exists())

    def test_run_stops_cleanly_after_one_pass(self):
        with patch.object(worker.signal, 'signal') as install, patch.object(worker, 'once') as cycle:
            def stop(*args):
                install.call_args_list[0].args[1](None, None)
                return {'state': 'ready', 'pending': 0}
            cycle.side_effect = stop
            self.assertEqual(worker.main(['run', '--vault', str(self.vault), '--state', str(self.state)]), 0)
            cycle.assert_called_once()
