"""Ask runsvc to recover a disconnected idle GitHub Actions listener."""
import argparse
import datetime as dt
import os
from pathlib import Path
import re
import signal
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


def idle_listener():
    """Fail closed on unexpected processes, child cgroups or listener sockets."""
    if any(path.is_dir() for path in CGROUP.iterdir()):
        return None
    listener = None
    supervisors = []
    for pid in (CGROUP / "cgroup.procs").read_text().split():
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


def main(check=False):
    eligible = should_recover(dt.datetime.now(dt.timezone.utc))
    if not eligible and not check:
        return
    pid = idle_listener()
    if pid is None:
        if check:
            print("No unambiguous idle listener")
        return
    if not eligible:
        print("Idle listener present; no fresh timeout streak or cooldown active")
        return
    pidfd = os.pidfd_open(pid)
    try:
        if not should_recover(dt.datetime.now(dt.timezone.utc)) or idle_listener() != pid:
            if check:
                print("Listener or timeout state changed")
            return
        if check:
            print("Idle listener eligible for recovery")
            return
        STATE.touch()
        signal.pidfd_send_signal(pidfd, signal.SIGINT)
        print(f"Requested idle runner listener recovery (PID {pid})", flush=True)
    finally:
        os.close(pidfd)


def watch():
    last_error = None
    while True:
        try:
            main()
            last_error = None
        except (OSError, ValueError, IndexError) as error:
            if type(error) != last_error:
                print(f"Runner recovery skipped: {type(error).__name__}", flush=True)
                last_error = type(error)
        time.sleep(5)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--check", action="store_true")
    mode.add_argument("--watch", action="store_true")
    if parser.parse_args().check:
        main(check=True)
    else:
        watch()
