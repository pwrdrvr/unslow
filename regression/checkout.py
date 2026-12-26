"""Check the local Federation CPU grant before launching a measurement."""
import json
import os
from pathlib import Path
import signal
import subprocess
import time


def identity(env):
    owners = [(backend, env[key]) for backend, key in (
        ("codex", "CODEX_THREAD_ID"),
        ("acp:antigravity", "ANTIGRAVITY_CONVERSATION_ID"),
    ) if env.get(key)]
    if len(owners) != 1:
        raise RuntimeError("Missing or ambiguous Federation thread identity")
    return owners[0]


def remaining(owner, snapshots, now):
    for snapshot in snapshots:
        capacity = snapshot.get("capacity")
        if snapshot.get("version") != 1 or not isinstance(capacity, int) or capacity < 1:
            continue
        for grant in snapshot["grants"]:
            if ((grant["backend"], grant["threadId"]) == owner
                    and grant["units"] == capacity and grant["deadlineAt"] > now):
                return (grant["deadlineAt"] - now) / 1000
    raise RuntimeError("No live whole-machine Federation CPU checkout for this thread")


def budget():
    owner = identity(os.environ)
    root = Path(os.environ.get("PWRAGENT_HOME", Path.home() / ".pwragent"))
    files = (root / "runtime/machine-cpu-budgets").glob("*.json")
    snapshots = (json.loads(path.read_text()) for path in files)
    return remaining(owner, snapshots, time.time() * 1000)


def measure(command, timeout, **kwargs):
    # /usr/bin/time forks the probe. Terminate the entire process group
    # if the checkout ends, the probe hangs or the runner is interrupted.
    if budget() < 5:
        raise RuntimeError("Extend the checkout before starting another measurement")
    deadline = time.monotonic() + timeout
    with subprocess.Popen(command, start_new_session=os.name != "nt", text=True,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE, **kwargs) as proc:
        try:
            while True:
                interval = min(budget() - 1, deadline - time.monotonic())
                if interval <= 0:
                    raise TimeoutError(f"Probe or checkout deadline reached: {command}")
                try:
                    output, errors = proc.communicate(timeout=min(interval, 1))
                    break
                except subprocess.TimeoutExpired:
                    pass
        except BaseException:
            if proc.poll() is None:
                if os.name == "nt":
                    # Include the server process launched by the driver.
                    try:
                        subprocess.run(["taskkill.exe", "/F", "/T", "/PID", str(proc.pid)],
                                       capture_output=True, check=False, timeout=5)
                    finally:
                        if proc.poll() is None:
                            proc.kill()
                else:
                    os.killpg(proc.pid, signal.SIGKILL)
            raise
        if proc.returncode:
            raise RuntimeError((command, errors))
        budget()
        return output, errors
