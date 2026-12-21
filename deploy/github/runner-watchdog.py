"""Supervise runsvc and request a systemd restart for a disconnected idle runner."""
import argparse
import datetime as dt
import os
from pathlib import Path
import re
import socket
import subprocess
import time

RUNNER = Path("/var/lib/zateya-runner")
PROC = Path("/proc")
CGROUP = Path("/sys/fs/cgroup/system.slice/zateya-runner.service")
STATE = Path("/var/lib/zateya-runner-recovery/last-attempt")
EVENT = re.compile(
    r"^\[(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})Z\s+"
    r"(WARN|ERR)\s+(GitHubActionsService|BrokerServer)\].*timed out",
    re.IGNORECASE,
)


def recent_timeouts(lines, now):
    """Require four consecutive paired broker errors at expected cadence."""
    errors = {}
    for line in lines:
        match = EVENT.match(line)
        if match:
            timestamp = dt.datetime.fromisoformat(match[1]).replace(tzinfo=dt.timezone.utc)
            errors.setdefault(timestamp, set()).add((match[2].upper(), match[3].lower()))
    timestamps = sorted(errors)[-4:]
    pair = {("WARN", "githubactionsservice"), ("ERR", "brokerserver")}
    return (
        len(timestamps) == 4
        and all(errors[timestamp] == pair for timestamp in timestamps)
        and all(100 <= (b - a).total_seconds() <= 120
                for a, b in zip(timestamps, timestamps[1:]))
        and 0 <= (now - timestamps[-1]).total_seconds() <= 8
    )


def network_sockets(proc):
    inodes = set()
    for protocol in ("tcp", "tcp6", "udp", "udp6"):
        rows = (proc / "net" / protocol).read_text().splitlines()[1:]
        inodes.update(row.split()[9] for row in rows)
    return any(target[8:-1] in inodes for target in
               (os.readlink(fd) for fd in (proc / "fd").iterdir())
               if target.startswith("socket:["))


def listener_old_enough(proc):
    """Require the listener to predate even the longest accepted timeout streak."""
    uptime = float((PROC / "uptime").read_text().split()[0])
    # The comm field can contain spaces and parentheses. Field 3 starts
    # after its closing parenthesis, so field 22 is at index 19.
    fields = (proc / "stat").read_text().rsplit(")", 1)[1].split()
    start_ticks = int(fields[19])
    return start_ticks >= 0 and uptime - start_ticks / os.sysconf("SC_CLK_TCK") >= 370


def idle_listener(supervisor_pid):
    """Fail closed on unexpected processes, child cgroups or listener sockets."""
    if any(path.is_dir() for path in CGROUP.iterdir()):
        return None
    listener = None
    supervisors = []
    pids = (CGROUP / "cgroup.procs").read_text().split()
    if str(supervisor_pid) not in pids:
        return None
    for pid in pids:
        if int(pid) == supervisor_pid:
            continue
        proc = PROC / pid
        command = (proc / "cmdline").read_bytes().split(b"\0")
        executable = Path(os.readlink(proc / "exe"))
        if executable == (RUNNER / "bin/Runner.Listener").resolve():
            if listener is not None:
                return None
            if not listener_old_enough(proc) or network_sockets(proc):
                return None
            listener = int(pid)
        elif executable.name in {"bash", "sh"} and os.fsencode(RUNNER / "runsvc.sh") in command:
            supervisors.append("shell")
        elif executable in {(RUNNER / f"externals/node{version}/bin/node").resolve()
                            for version in (20, 24)}:
            if not {os.fsencode(RUNNER / "bin/RunnerService.js"), b"./bin/RunnerService.js"}.intersection(command):
                return None
            supervisors.append("node")
        else:
            return None
    return listener if sorted(supervisors) == ["node", "shell"] else None


def should_recover(now):
    if STATE.exists() and now.timestamp() - STATE.stat().st_mtime < 1800:
        return False
    logs = sorted((RUNNER / "_diag").glob("Runner_*.log"), key=lambda path: path.stat().st_mtime)
    if not logs:
        return False
    if now.timestamp() - logs[-1].stat().st_mtime > 10:
        return False
    with logs[-1].open("rb") as stream:
        stream.seek(max(0, stream.seek(0, os.SEEK_END) - 262144))
        return recent_timeouts(stream.read().decode(errors="replace").splitlines(), now)


def read_main_pid():
    result = subprocess.run(
        ["systemctl", "show", "zateya-runner.service", "--property=MainPID", "--value"],
        check=True, capture_output=True, text=True,
    )
    return int(result.stdout)


def notify_watchdog(address):
    if address.startswith("@"):
        address = "\0" + address[1:]
    with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as channel:
        channel.connect(address)
        channel.sendall(b"WATCHDOG=trigger")


def check_recovery(notify_address, check=False, supervisor_pid=None):
    if supervisor_pid is None:
        supervisor_pid = os.getpid()
    eligible = should_recover(dt.datetime.now(dt.timezone.utc))
    if not eligible and not check:
        return
    pid = idle_listener(supervisor_pid)
    if pid is None:
        if check:
            print("No unambiguous idle listener")
        return
    if not eligible:
        print("Idle listener present; no fresh timeout streak or cooldown active")
        return
    if not should_recover(dt.datetime.now(dt.timezone.utc)) or idle_listener(supervisor_pid) != pid:
        if check:
            print("Listener or timeout state changed")
        return
    if check:
        print("Idle listener eligible for recovery")
        return
    STATE.touch()
    notify_watchdog(notify_address)
    print(f"Requested systemd watchdog recovery (listener PID {pid})", flush=True)


def run():
    address = os.environ.pop("NOTIFY_SOCKET")
    with subprocess.Popen([str(RUNNER / "runsvc.sh")], cwd=RUNNER) as child:
        last_error = None
        while child.poll() is None:
            try:
                check_recovery(address)
                last_error = None
            except (OSError, ValueError, IndexError) as error:
                if type(error) != last_error:
                    print(f"Runner recovery skipped: {type(error).__name__}", flush=True)
                    last_error = type(error)
            try:
                return child.wait(timeout=5)
            except subprocess.TimeoutExpired:
                continue
        return child.returncode


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--check", action="store_true")
    mode.add_argument("--run", action="store_true")
    if parser.parse_args().check:
        check_recovery(None, check=True, supervisor_pid=read_main_pid())
    else:
        raise SystemExit(run())
