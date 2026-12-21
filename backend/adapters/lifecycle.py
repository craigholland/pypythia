"""Per-user control, independent of desktop, RPC and database availability."""

import os
import secrets
import subprocess as sp
import sys
import time

from backend.adapters import paths
from backend.adapters.native import take_lock
from backend.adapters.runtime import HERE, event, read, write

ACTIVE = ("starting", "running", "recovering")
MAX_FAILURES = 4
READY_TIMEOUT = 40
STABLE_SECONDS = 60
STALE = "Supervisor missing. Use stop to drain a remaining backend, or reset if idle, then start."


def state():
    """Read the latest supervisor record, treating absence as a fresh installation."""
    return read("state.json") if paths.control("state.json").exists() else {"state": "new"}


def action(launch: str):
    """Return only operator intent addressed to this launch, ignoring stale commands."""
    if paths.control("intent.json").exists():
        intent = read("intent.json")
        if intent["launch"] == launch:
            return intent["action"]
    return None


def record(status, launch, **extra):
    """Publish the supervisor state and append matching lifecycle telemetry."""
    write("state.json", dict(state=status, launch=launch, supervisor=os.getpid(), **extra))
    event(status, **extra)


def supervise(explicit, expected_launch=None):
    """Own the supervisor lock and restart eligible failures within the launch budget."""
    lock = take_lock("supervisor")
    if not lock:
        return
    previous = state()
    if expected_launch is not None and previous.get("launch", "") != expected_launch:
        return  # Delayed start command from before a subsequent operator stop.
    if previous["state"] != "new" and not (explicit and previous["state"] == "stopped"):
        return
    failures = previous.get("failures", [])
    while True:
        launch = secrets.token_hex(16)
        record("starting", launch, failures=failures)
        try:
            proc = sp.Popen(
                [sys.executable, "-B", "-m", "backend.server"],
                env=os.environ
                | {"PYPYTHIA_LAUNCH": launch, "PYPYTHIA_SUPERVISOR": str(os.getpid())},
                cwd=HERE.parent,
                stdin=sp.DEVNULL,
                creationflags=sp.CREATE_NO_WINDOW,
            )
        except OSError as exc:
            code, detail = 78, f"Backend launch failed: {exc}"
        else:
            code, detail = watch(proc, launch, failures)
        requested = action(launch)
        if requested == "restart":
            continue
        if requested == "stop":
            record("stopped", launch, failures=failures)
            return
        failures.append(time.time())
        if code == 78 or len(failures) >= MAX_FAILURES:
            if code == 78 and paths.control("rejection.json").exists():
                rejection = read("rejection.json")
                if rejection["launch"] == launch:
                    detail = rejection["reason"]
            reason = f"{detail}. Check backend.log, repair, then run reset and start."
            if len(failures) >= MAX_FAILURES:
                reason = f"Restart limit reached ({len(failures)} failures). {reason}"
            record("failed", launch, reason=reason, exit_code=code, failures=failures)
            return
        record("recovering", launch, exit_code=code, failures=failures, reason=detail)
        time.sleep(0.4 * 2 ** (len(failures) - 1))
        if action(launch) == "stop":
            record("stopped", launch, failures=failures)
            return


def watch(proc, launch, failures):
    """Track readiness and stop deadlines, returning the child exit code and failure detail."""
    start = time.monotonic()
    ready_at = deadline = None
    timeout = False
    while proc.poll() is None:
        now = time.monotonic()
        if action(launch):
            if deadline is None:
                deadline = now + 12
            if now >= deadline:
                terminate_backend(proc, launch)
        elif ready_at is None:
            if paths.control("ready.json").exists() and read("ready.json")["launch"] == launch:
                ready_at = now
                record("running", launch, failures=failures)
            elif now - start >= READY_TIMEOUT:
                timeout = True
                terminate_backend(proc, launch)
        elif failures and now - ready_at >= STABLE_SECONDS:
            # Only continuously ready time earns a fresh budget. Outages never do.
            failures.clear()
            record("running", launch, failures=failures)
        time.sleep(0.1)
    code = proc.wait()
    detail = f"Readiness timeout after {READY_TIMEOUT}s" if timeout else f"Backend exit {code}"
    return code, detail


def terminate_backend(proc, launch):
    """Stop only the owned process tree after a deadline, never trusting a persisted PID."""
    # The Popen handle belongs to this launch. A Windows venv may also have
    # launched the actual interpreter as its child. Never follow a saved PID.
    import psutil

    try:
        parent = psutil.Process(proc.pid)
        if proc.poll() is not None:
            return
        for child in parent.children():
            if child.environ().get("PYPYTHIA_LAUNCH") == launch:
                child.kill()
    except psutil.NoSuchProcess:
        pass
    if proc.poll() is None:
        proc.kill()


def repair(cmd, current):
    """Called only while holding the exclusive supervisor lock."""
    if state() != current:
        raise SystemExit("Lifecycle changed. Refresh status.")
    if cmd == "stop" and current["state"] in ACTIVE:
        # A live orphan can still drain this particular launch. Do not kill it.
        write("intent.json", {"launch": current["launch"], "action": "stop"})
        until = time.monotonic() + 12
        while not (backend := take_lock("backend")):
            if time.monotonic() >= until:
                raise SystemExit("Backend still owns its lock. Inspect backend.log and retry stop.")
            time.sleep(0.1)
    elif cmd == "reset" and current["state"] in (*ACTIVE, "failed"):
        backend = take_lock("backend")
        if not backend:
            raise SystemExit("Backend still owns its lock. Use stop before reset.")
    else:
        raise SystemExit(STALE if current["state"] in ACTIVE else "Nothing to repair")
    with backend:
        failures = [] if current["state"] == "failed" else current.get("failures", [])
        record("stopped", "", failures=failures)


def control(cmd):
    """Route explicit operator intent to the live supervisor or repair an idle runtime."""
    current = state()
    status = current["state"]
    if cmd == "reset" or status in ACTIVE:
        owner = take_lock("supervisor")
        if owner:
            with owner:
                if cmd == "open":
                    return
                return repair(cmd, current)
        if cmd == "reset":
            raise SystemExit("Supervisor is active. Stop it before reset.")
    if cmd in ("stop", "restart"):
        if status not in ACTIVE:
            raise SystemExit("No active backend")
        write("intent.json", {"launch": current["launch"], "action": cmd})
    elif cmd in ("start", "open"):
        if status == "failed":
            raise SystemExit(current["reason"])
        if cmd == "open" and status == "stopped":
            return
        if status in ("stopped", "new"):
            with paths.log("backend.log").open("a") as log:
                sp.Popen(
                    [
                        sys.executable,
                        "-B",
                        "-m",
                        "backend.lifecycle",
                        "supervise",
                        cmd,
                        current.get("launch", ""),
                    ],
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


def main():
    """Set child thread limits and distinguish detached supervision from operator commands."""
    from backend.adapters.runtime import limit_threads

    limit_threads()
    if sys.argv[1] == "supervise":
        supervise(sys.argv[2] == "start", sys.argv[3])
    else:
        control(sys.argv[1])
