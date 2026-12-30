"""Recover an idle runner on broker timeouts or a stalled GitHub deployment."""
import argparse
import datetime as dt
import http.client
import json
import os
from pathlib import Path
import re
import socket
import subprocess
import threading
import time
import urllib.request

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


def idle_listener(supervisor_pid, *, allow_socket=False):
    """Require the exact idle process tree. Only queue evidence permits sockets."""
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
            if not listener_old_enough(proc) or (not allow_socket and network_sockets(proc)):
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


API = "https://api.github.com/repos/pastukhov/zateya/actions/"
POLL = 180
TRIGGER = threading.Lock()


def github(path):
    # Fixed public endpoints only. No runner credentials, proxy or job-provided URLs.
    request = urllib.request.Request(API + path, headers={"Cache-Control": "no-cache"})
    with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(request, timeout=6) as response:
        payload = response.read(1048577)
    if len(payload) > 1048576:
        raise ValueError("oversized response")
    return json.loads(payload)


def unassigned(job, run_id):
    return (job["run_id"] == run_id and job["run_attempt"] == 1
            and job["head_branch"] == "main" and job["name"] == "restart"
            and job["status"] == "queued" and job["runner_id"] in (None, 0)
            and job["runner_name"] in (None, "")
            and set(job["labels"]) == {"self-hosted", "linux", "zateya-deploy"}
            and type(job["id"]) is int and job["id"] > 0)


def pending_job(get):
    runs = get("workflows/deploy.yml/runs?branch=main&event=push&per_page=20")["workflow_runs"]
    # Deployment concurrency permits only one active run. A pending successor
    # waiting for the concurrency group has no runnable restart job.
    active = [r for r in runs if r["status"] in ("queued", "in_progress")
              and r["run_attempt"] == 1 and r["event"] == "push" and r["head_branch"] == "main"
              and r["path"] == ".github/workflows/deploy.yml"
              and (r["head_repository"] or {}).get("full_name") == "pastukhov/zateya"]
    if len(active) != 1 or type(active[0]["id"]) is not int:
        return None
    run_id = active[0]["id"]
    jobs = get(f"runs/{run_id}/jobs")["jobs"]
    candidates = [job for job in jobs if unassigned(job, run_id)]
    return candidates[0] if len(candidates) == 1 else None


def cooling(now):
    return STATE.exists() and now.timestamp() - STATE.stat().st_mtime < 1800


def check_queue(address, previous, now, get=github):
    if cooling(now):
        return None
    job = pending_job(get)
    if job is None:
        return None
    identity = job["run_id"], job["id"]
    age = (now - dt.datetime.fromisoformat(job["created_at"])).total_seconds()
    print(f"Queued restart job={job['id']} age_s={int(age)}", flush=True)
    if identity != previous or age < 300:
        return identity
    # A long-poll socket is normal even when the listener stopped taking work.
    pid = idle_listener(os.getpid(), allow_socket=True)
    if pid is None:
        print("Queue recovery deferred: runner not demonstrably idle", flush=True)
        return identity
    fresh = get(f"jobs/{job['id']}")
    if not unassigned(fresh, identity[0]) or fresh["id"] != identity[1]:
        return None
    with TRIGGER:
        if cooling(dt.datetime.now(dt.timezone.utc)) or idle_listener(os.getpid(), allow_socket=True) != pid:
            return None
        STATE.touch()
        notify_watchdog(address)
        print(f"Requested systemd recovery for queued restart job={job['id']} listener={pid}", flush=True)
    return None


def watch_queue(address):
    # Keep network delays off the five-second local watchdog loop.
    print(f"Watching GitHub deployment queue every {POLL}s", flush=True)
    previous = None
    while True:
        try:
            previous = check_queue(address, previous, dt.datetime.now(dt.timezone.utc))
        except (OSError, ValueError, TypeError, KeyError, AttributeError, IndexError,
                http.client.HTTPException, OverflowError) as error:
            previous = None
            print(f"Queue check skipped: {type(error).__name__}", flush=True)
        time.sleep(POLL)


def should_recover(now):
    if cooling(now):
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
        threading.Thread(target=watch_queue, args=(address,), daemon=True).start()
        last_error = None
        while child.poll() is None:
            try:
                with TRIGGER:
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
    mode.add_argument("--check-queue", action="store_true")
    args = parser.parse_args()
    if args.check_queue:
        job = pending_job(github)
        print(f"Unassigned restart job {job['id']}" if job else "No unambiguous queued restart")
    elif args.check:
        check_recovery(None, check=True, supervisor_pid=read_main_pid())
    else:
        raise SystemExit(run())
