import datetime as dt
import importlib.util
from pathlib import Path
from unittest.mock import Mock

import pytest

SPEC = importlib.util.spec_from_file_location("recovery", Path(__file__).with_name("runner-watchdog.py"))
recovery = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(recovery)
NOW = dt.datetime(2026, 12, 21, 20, 5, 50, tzinfo=dt.timezone.utc)


def streak(offsets):
    lines = []
    for offset in offsets:
        stamp = (NOW - dt.timedelta(seconds=offset)).strftime("%Y-%m-%d %H:%M:%SZ")
        lines.extend([
            f"[{stamp} WARN GitHubActionsService] The request timed out.",
            f"[{stamp} ERR  BrokerServer] The request timed out.",
        ])
    return lines


@pytest.mark.parametrize("offsets, expected", [
    ([330, 220, 110, 0], True),
    ([330, 220, 110], False),
    ([339, 229, 119, 9], False),
    ([330, 220, 0, 0], False),
    ([440, 220, 110, 0], False),
])
def test_timeout_streak(offsets, expected):
    assert recovery.recent_timeouts(streak(offsets), NOW) is expected


def test_unpaired_errors():
    assert not recovery.recent_timeouts(streak([330, 220, 110, 0])[:-1], NOW)


def test_cooldown(tmp_path, monkeypatch):
    state = tmp_path / "last-attempt"
    state.touch()
    monkeypatch.setattr(recovery, "STATE", state)
    assert not recovery.should_recover(dt.datetime.now(dt.timezone.utc))


@pytest.mark.parametrize("listeners, dry_run, sent", [
    ([123, 123], False, True),
    ([123, 123], True, False),
    ([123, None], False, False),
    ([None], False, False),
])
def test_signal_gate(monkeypatch, listeners, dry_run, sent):
    monkeypatch.setattr(recovery, "should_recover", lambda now: True)
    monkeypatch.setattr(recovery, "idle_listener", Mock(side_effect=listeners))
    send = Mock()
    state = Mock()
    monkeypatch.setattr(recovery, "notify_watchdog", send)
    monkeypatch.setattr(recovery, "STATE", state)
    recovery.check_recovery("test", dry_run)
    assert send.called is sent
    assert state.touch.called is sent


def test_idle_listener_layout(tmp_path, monkeypatch):
    runner = tmp_path / "runner"
    proc = tmp_path / "proc"
    cgroup = tmp_path / "cgroup"
    cgroup.mkdir()
    monkeypatch.setattr(recovery, "RUNNER", runner)
    monkeypatch.setattr(recovery, "PROC", proc)
    monkeypatch.setattr(recovery, "CGROUP", cgroup)
    monkeypatch.setattr(recovery, "network_sockets", lambda proc: False)
    monkeypatch.setattr(recovery.os, "sysconf", lambda key: 100)
    proc.mkdir()
    (proc / "uptime").write_text("1000.00 1500.00\n")
    (runner / "bin.version").mkdir(parents=True)
    (runner / "bin").symlink_to(runner / "bin.version")

    def process(pid, executable, args):
        directory = proc / str(pid)
        directory.mkdir(parents=True)
        (directory / "exe").symlink_to(executable)
        (directory / "cmdline").write_bytes(b"\0".join(str(arg).encode() for arg in args))

    process(1, "/bin/bash", ["/bin/bash", runner / "runsvc.sh"])
    process(2, runner / "externals/node24/bin/node", ["./externals/node24/bin/node", "./bin/RunnerService.js"])
    process(3, runner / "bin.version/Runner.Listener", [runner / "bin/Runner.Listener", "run"])
    (cgroup / "cgroup.procs").write_text("1\n2\n3\n5\n")
    stat = proc / "3/stat"
    stat.write_text("3 (Runner) Listener) S " + "0 " * 18 + "63000")
    assert recovery.idle_listener(5) == 3
    monkeypatch.setattr(recovery, "network_sockets", lambda proc: True)
    assert recovery.idle_listener(5) is None
    assert recovery.idle_listener(5, allow_socket=True) == 3
    stat.write_text("3 (Runner) Listener) S " + "0 " * 18 + "63001")
    assert recovery.idle_listener(5) is None
    stat.write_text("3 (Runner) Listener) S " + "0 " * 18 + "63000")
    process(4, runner / "bin.version/Runner.Worker", ["Runner.Worker"])
    (cgroup / "cgroup.procs").write_text("1\n2\n3\n4\n5\n")
    assert recovery.idle_listener(5) is None
    assert recovery.idle_listener(5, allow_socket=True) is None


def test_network_socket_blocks_recovery(tmp_path):
    (tmp_path / "net").mkdir()
    (tmp_path / "fd").mkdir()
    for name in ("tcp", "tcp6", "udp", "udp6"):
        (tmp_path / "net" / name).write_text("header\n0: addr peer 01 q t r uid timer 12345\n")
    (tmp_path / "fd/1").symlink_to("socket:[67890]")
    assert not recovery.network_sockets(tmp_path)
    (tmp_path / "fd/2").symlink_to("socket:[12345]")
    assert recovery.network_sockets(tmp_path)


def test_run_supervises_child(monkeypatch):
    monkeypatch.setattr(recovery, "watch_queue", Mock())
    action = Mock(side_effect=[ProcessLookupError(), None])
    monkeypatch.setattr(recovery, "check_recovery", action)
    monkeypatch.setenv("NOTIFY_SOCKET", "@test")
    child = Mock()
    child.poll.return_value = None
    child.wait.side_effect = [recovery.subprocess.TimeoutExpired("runsvc", 5), 7]
    context = Mock()
    context.__enter__ = Mock(return_value=child)
    context.__exit__ = Mock(return_value=False)

    def launch(*args, **kwargs):
        assert "NOTIFY_SOCKET" not in recovery.os.environ
        return context

    monkeypatch.setattr(recovery.subprocess, "Popen", launch)
    assert recovery.run() == 7
    assert action.call_count == 2


def test_notify_watchdog_uses_datagram(tmp_path):
    address = str(tmp_path / "notify")
    with recovery.socket.socket(recovery.socket.AF_UNIX, recovery.socket.SOCK_DGRAM) as receiver:
        receiver.bind(address)
        receiver.settimeout(1)
        recovery.notify_watchdog(address)
        assert receiver.recv(128) == b"WATCHDOG=trigger"


def queued():
    return dict(id=19, run_id=12, run_attempt=1, head_branch='main', name='restart',
                labels=['self-hosted', 'linux', 'zateya-deploy'], status='queued',
                runner_id=None, runner_name='', created_at='2026-12-21T20:00:00Z')


def workflow():
    return dict(id=12, event='push', head_branch='main', run_attempt=1, status='in_progress',
                path='.github/workflows/deploy.yml', head_repository={'full_name': 'pastukhov/zateya'})


@pytest.mark.parametrize('change', [dict(event='pull_request'), dict(run_attempt=2), dict(head_branch='other'),
                                    dict(path='other'), dict(status='completed'), dict(head_repository=None)])
def test_wrong_run(change):
    get = Mock(return_value={'workflow_runs': [dict(workflow(), **change)]})
    assert recovery.pending_job(get) is None
    assert get.call_count == 1


@pytest.mark.parametrize('change', [dict(name='test'), dict(run_attempt=2), dict(status='in_progress'),
                                    dict(labels=['self-hosted']), dict(runner_name='busy'), dict(runner_id=1),
                                    dict(head_branch='other'), dict(run_id=15)])
def test_wrong_job(change):
    get = Mock(side_effect=[{'workflow_runs':[workflow()]}, {'jobs':[dict(queued(), **change)]}])
    assert recovery.pending_job(get) is None


@pytest.mark.parametrize('final, listeners, sent', [
    ({}, [123, 123], True), ({'runner_id': 2}, [123], False),
    ({'id': 42}, [123], False), ({'status': 'completed'}, [123], False),
    ({}, [None], False), ({}, [123, None], False), ({}, [123, 777], False),
])
def test_watch_queue(monkeypatch, tmp_path, final, listeners, sent):
    monkeypatch.setattr(recovery, 'STATE', tmp_path/'attempt')
    monkeypatch.setattr(recovery, 'idle_listener', Mock(side_effect=listeners))
    send = Mock()
    monkeypatch.setattr(recovery, 'notify_watchdog', send)
    get = Mock(side_effect=[{'workflow_runs':[workflow()]}, {'jobs':[queued()]}]*2 +
                           [dict(queued(), **final)])
    first = recovery.check_queue('test', None, NOW-dt.timedelta(seconds=180), get)
    assert first and not send.called
    recovery.check_queue('test', first, NOW, get)
    assert send.called == sent
    assert recovery.STATE.exists() == sent


def test_new_job_or_cooldown_does_not_restart(monkeypatch, tmp_path):
    monkeypatch.setattr(recovery, 'STATE', tmp_path/'attempt')
    get = Mock(side_effect=[{'workflow_runs':[workflow()]}, {'jobs':[queued()]}]*3)
    first = recovery.check_queue('test', None, NOW, get)
    assert recovery.check_queue('test', (12, 88), NOW, get) == first
    recovery.STATE.touch()
    assert recovery.check_queue('test', first, NOW, get) is None


def test_queue_error_forgets_previous_poll(monkeypatch):
    action = Mock(side_effect=[(12, 19), recovery.http.client.IncompleteRead(b''), None])
    monkeypatch.setattr(recovery, 'check_queue', action)
    monkeypatch.setattr(recovery.time, 'sleep', Mock(side_effect=[None, None, StopIteration]))
    with pytest.raises(StopIteration):
        recovery.watch_queue('test')
    assert [call.args[1] for call in action.call_args_list] == [None, (12, 19), None]


def test_fresh_job_cannot_trigger(monkeypatch, tmp_path):
    monkeypatch.setattr(recovery, 'STATE', tmp_path/'attempt')
    get = Mock(side_effect=[{'workflow_runs':[workflow()]}, {'jobs':[queued()]}])
    assert recovery.check_queue('test', (12, 19), NOW-dt.timedelta(seconds=60), get) == (12, 19)
    assert get.call_count == 2


def test_recheck_timeout_never_signals(monkeypatch, tmp_path):
    monkeypatch.setattr(recovery, 'STATE', tmp_path/'attempt')
    monkeypatch.setattr(recovery, 'idle_listener', lambda *args, **kwargs: 123)
    get = Mock(side_effect=[{'workflow_runs':[workflow()]}, {'jobs':[queued()]}, TimeoutError()])
    with pytest.raises(TimeoutError):
        recovery.check_queue('test', (12, 19), NOW, get)
    assert not recovery.STATE.exists()


def test_job_with_runner_group_only_is_not_an_assignment():
    job = dict(queued(), runner_id=0, runner_group_id=1)
    assert recovery.unassigned(job, 12)
