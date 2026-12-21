import datetime as dt
import importlib.util
from pathlib import Path
from unittest.mock import Mock

import pytest

SPEC = importlib.util.spec_from_file_location("recovery", Path(__file__).with_name("runner-recovery.py"))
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
    monkeypatch.setattr(recovery.os, "pidfd_open", Mock(return_value=4))
    monkeypatch.setattr(recovery.os, "close", Mock())
    send = Mock()
    state = Mock()
    monkeypatch.setattr(recovery.signal, "pidfd_send_signal", send)
    monkeypatch.setattr(recovery, "STATE", state)
    recovery.main(dry_run)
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
    (cgroup / "cgroup.procs").write_text("1\n2\n3\n")
    stat = proc / "3/stat"
    stat.write_text("3 (Runner) Listener) S " + "0 " * 18 + "63000")
    assert recovery.idle_listener() == 3
    stat.write_text("3 (Runner) Listener) S " + "0 " * 18 + "63001")
    assert recovery.idle_listener() is None
    stat.write_text("3 (Runner) Listener) S " + "0 " * 18 + "63000")
    process(4, runner / "bin.version/Runner.Worker", ["Runner.Worker"])
    (cgroup / "cgroup.procs").write_text("1\n2\n3\n4\n")
    assert recovery.idle_listener() is None


def test_network_socket_blocks_recovery(tmp_path):
    (tmp_path / "net").mkdir()
    (tmp_path / "fd").mkdir()
    for name in ("tcp", "tcp6", "udp", "udp6"):
        (tmp_path / "net" / name).write_text("header\n0: addr peer 01 q t r uid timer 12345\n")
    (tmp_path / "fd/1").symlink_to("socket:[67890]")
    assert not recovery.network_sockets(tmp_path)
    (tmp_path / "fd/2").symlink_to("socket:[12345]")
    assert recovery.network_sockets(tmp_path)


def test_watch_recovers_from_disappearing_process(monkeypatch):
    action = Mock(side_effect=[ProcessLookupError(), None])
    monkeypatch.setattr(recovery, "main", action)
    monkeypatch.setattr(recovery.time, "sleep", Mock(side_effect=[None, KeyboardInterrupt()]))
    with pytest.raises(KeyboardInterrupt):
        recovery.watch()
    assert action.call_count == 2


def test_real_pidfd_only_signals_disposable_child(tmp_path, monkeypatch):
    import signal
    import subprocess

    child = subprocess.Popen(["sleep", "30"])
    try:
        state = tmp_path / "attempt"
        monkeypatch.setattr(recovery, "STATE", state)
        monkeypatch.setattr(recovery, "idle_listener", lambda: child.pid)
        monkeypatch.setattr(recovery, "should_recover", lambda now: True)
        recovery.main(check=True)
        assert not state.exists() and child.poll() is None
        recovery.main()
        assert child.wait(timeout=5) == -signal.SIGINT
        assert state.exists()
    finally:
        if child.poll() is None:
            child.kill()
        child.wait()
