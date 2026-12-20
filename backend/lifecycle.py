"""Per-user control, independent of desktop, RPC and database availability."""

import os
import secrets
import subprocess as sp
import sys
import time

from .native import take_lock
from .runtime import HERE, HOME, event, read, write


def state():
    return read("state.json") if (HOME / "state.json").exists() else {"state": "new"}


def action(launch: str):
    if (HOME / "intent.json").exists():
        intent = read("intent.json")
        if intent["launch"] == launch:
            return intent["action"]
    return None


def record(status, launch, **extra):
    write("state.json", dict(state=status, launch=launch, supervisor=os.getpid(), **extra))
    event(status, **extra)


def supervise(explicit):
    lock = take_lock("supervisor")
    if not lock:
        return
    previous = state()
    if previous["state"] == "failed" or (previous["state"] == "stopped" and not explicit):
        return
    failures = previous.get("failures", [])
    while True:
        launch = secrets.token_hex(16)
        record("starting", launch, failures=failures)
        proc = sp.Popen(
            [sys.executable, "-B", "-m", "backend.server"],
            env=os.environ | {"PYPYTHIA_LAUNCH": launch, "PYPYTHIA_SUPERVISOR": str(os.getpid())},
            cwd=HERE.parent,
            stdin=sp.DEVNULL,
            creationflags=sp.CREATE_NO_WINDOW,
        )
        deadline = None
        ready = False
        start = time.monotonic()
        while proc.poll() is None:
            if action(launch):
                if deadline is None:
                    deadline = time.monotonic() + 12
                if time.monotonic() > deadline:
                    terminate_backend(proc)
            elif not ready:
                if (HOME / "ready.json").exists() and read("ready.json")["launch"] == launch:
                    ready = True
                    record("running", launch, failures=failures)
                elif time.monotonic() - start > 40:
                    terminate_backend(proc)
            time.sleep(0.1)
        code = proc.wait()
        requested = action(launch)
        if requested == "restart":
            continue
        if requested == "stop":
            record("stopped", launch)
            return
        now = time.time()
        failures = [stamp for stamp in failures if stamp > now - 60] + [now]
        if code == 78 or len(failures) >= 4:
            reason = "Restart limit reached. Check backend.log and repair before reset."
            if code == 78 and (HOME / "rejection.json").exists():
                rejection = read("rejection.json")
                if rejection["launch"] == launch:
                    reason = rejection["reason"]
            record("failed", launch, reason=reason, exit_code=code, failures=failures)
            return
        record("recovering", launch, exit_code=code, failures=failures)
        time.sleep(0.4 * 2 ** (len(failures) - 1))
        if action(launch) == "stop":
            record("stopped", launch)
            return


def terminate_backend(proc):
    # Windows venv launchers can outlive or hide the actual Python child.
    import psutil

    try:
        parent = psutil.Process(proc.pid)
        for child in parent.children():
            child.kill()
        proc.kill()
    except psutil.NoSuchProcess:
        pass


def control(cmd):
    current = state()
    status = current["state"]
    if cmd == "reset":
        lock = take_lock("supervisor")
        if not lock or status != "failed":
            raise SystemExit("Reset requires a stopped, failed supervisor")
        record("stopped", "")
        return
    if cmd in ("stop", "restart"):
        if status not in ("starting", "running", "recovering"):
            raise SystemExit("No active backend")
        write("intent.json", {"launch": current["launch"], "action": cmd})
    elif cmd in ("start", "open"):
        if status == "failed":
            raise SystemExit(current["reason"])
        if cmd == "open" and status == "stopped":
            return
        if status in ("stopped", "new"):
            with (HOME / "backend.log").open("a") as log:
                sp.Popen(
                    [sys.executable, "-B", "-m", "backend.lifecycle", "supervise", cmd],
                    cwd=HERE.parent,
                    stdin=sp.DEVNULL,
                    stdout=log,
                    stderr=log,
                    close_fds=True,
                    creationflags=sp.DETACHED_PROCESS
                    | sp.CREATE_NEW_PROCESS_GROUP
                    | sp.CREATE_BREAKAWAY_FROM_JOB,
                )
    else:
        raise SystemExit("Expected start, stop, restart, open or reset")
    until = time.monotonic() + 45
    while time.monotonic() < until:
        snap = state()
        if snap["state"] == "failed":
            raise SystemExit(snap["reason"])
        if cmd == "stop" and snap["state"] == "stopped" and take_lock("supervisor"):
            return
        if (
            cmd != "stop"
            and snap["state"] == "running"
            and (cmd != "restart" or snap["launch"] != current.get("launch"))
        ):
            return
        time.sleep(0.1)
    raise SystemExit("Lifecycle timeout. Inspect backend.log and state.json.")


if __name__ == "__main__":
    if sys.argv[1] == "supervise":
        supervise(sys.argv[2] == "start")
    else:
        control(sys.argv[1])
