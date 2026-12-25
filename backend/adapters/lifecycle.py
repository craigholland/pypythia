"""Per-user control, independent of desktop, RPC and database availability."""

import os
import secrets
import subprocess as sp
import sys
import threading
import time
from contextlib import closing
from dataclasses import asdict
from datetime import UTC, datetime

from backend.adapters import loopback, paths
from backend.adapters.journal import Journal, Writer, observed
from backend.adapters.native import take_lock
from backend.adapters.runtime import HERE, event, read, require_active, write
from backend.domain.history import Transition

ACTIVE = ("starting", "running", "recovering")
MAX_FAILURES = 4
READY_TIMEOUT = 40
STABLE_SECONDS = 60
STALE = "Supervisor missing. Use stop to drain a remaining backend, or reset if idle, then start."


def state():
    """Read the latest supervisor record, treating absence as a fresh installation."""
    return read("state.json") if paths.control("state.json").exists() else {"state": "new"}


def action(launch: str):
    """Return only intent addressed to this launch, ignoring stale commands."""
    if paths.control("intent.json").exists():
        intent = read("intent.json")
        if intent["launch"] == launch:
            return intent["action"]
    return None


def utc_now() -> datetime:
    """Read wall time for X.509 validity, independently of monotonic process deadlines."""
    return datetime.now(UTC)


def intent_lock():
    """Serialize short command and launch handoffs, never a child shutdown or key generation."""
    for _ in range(200):
        if lock := take_lock("intent"):
            return lock
        time.sleep(0.01)
    raise SystemExit("Lifecycle intent busy. Refresh status and retry.")


def request(launch: str, command: str) -> None:
    """Publish only for the observed launch. Renewal always yields to operator intent."""
    guard = take_lock("intent") if command == "renew" else intent_lock()
    if guard is None:
        return  # An operator has the lock. Recheck on the next supervisor poll.
    with guard:
        if state().get("launch") != launch:
            raise SystemExit("Lifecycle changed. Refresh status.")
        pending = action(launch)
        if pending == "stop" or (pending and command == "renew"):
            return
        write("intent.json", {"launch": launch, "action": command})


class Recorder:
    """Keep the latest confirmed lifecycle observation recoverable from supervisor state."""

    KINDS = {
        "running": "backend_started",
        "recovering": "backend_recovering",
        "failed": "backend_failed",
        "stopped": "backend_stopped",
    }

    MAX_PENDING = 32

    def __init__(self, writer: Writer, previous: dict):
        """Retry the unacknowledged prefix before replaying the latest confirmation."""
        self.writer = writer
        if previous.get("history_incomplete") is True:
            self.writer.incomplete.set()
        self.last: Transition | None = None
        self.pending: list[tuple[Transition, threading.Event]] = []
        pending = previous.get("pending_transitions", [])
        if not isinstance(pending, list) or len(pending) > self.MAX_PENDING:
            self._gap()
        else:
            for item in pending:
                self._restore(item)
        if "transition" in previous:
            self.last = self._restore(previous["transition"], previous)

    def _gap(self):
        """Signal a lost confirmation before replacing its only durable record."""
        self.writer.incomplete.set()

    def _restore(self, raw, current: dict | None = None) -> Transition | None:
        """Reject corrupted state without forwarding arbitrary details into history."""
        try:
            item = Transition(**raw)
            if item.kind not in self.KINDS.values():
                raise ValueError("Unexpected confirmation")
            if (
                current
                and current.get("state") != "starting"
                and (
                    self.KINDS.get(current.get("state", "")) != item.kind
                    or current.get("launch") != item.launch
                )
            ):
                raise ValueError("Mismatched confirmation")
        except ValueError, TypeError:
            self._gap()
            return None
        self.pending.append((item, self.writer.publish(item)))
        return item

    def record(self, status: str, launch: str, **extra):
        """Flush confirmations before queueing. Keep predecessors until positive acknowledgment."""
        kind = self.KINDS.get(status)
        changed = not self.last or (self.last.kind, self.last.launch) != (kind, launch)
        if kind and changed:
            self.last = observed(kind, launch)
        self.pending = [(item, ack) for item, ack in self.pending if not ack.is_set()]
        if len(self.pending) > self.MAX_PENDING:
            self._gap()
            self.pending = self.pending[-self.MAX_PENDING :]
        if self.writer.incomplete.is_set():
            extra["history_incomplete"] = True
        older = [asdict(item) for item, _ in self.pending if item != self.last]
        if older:
            extra["pending_transitions"] = older
        if self.last:
            confirmation = asdict(self.last)
            del confirmation["worker_type"]
            extra["transition"] = confirmation
        write("state.json", dict(state=status, launch=launch, supervisor=os.getpid(), **extra))
        if kind and changed and self.last:
            self.pending.append((self.last, self.writer.publish(self.last)))
        event(status, **extra)


def supervise(explicit, expected_launch=None):
    """Own the supervisor lock and restart eligible failures within the launch budget."""
    lock = take_lock("supervisor")
    if not lock:
        return
    require_active(read("settings.json"))
    previous = state()
    if expected_launch is not None and previous.get("launch", "") != expected_launch:
        return  # Delayed start command from before a subsequent operator stop.
    if previous["state"] != "new" and not (explicit and previous["state"] == "stopped"):
        return
    with closing(Writer(Journal())) as writer:
        run_launches(Recorder(writer, previous), previous.get("failures", []))


def run_launches(recorder: Recorder, failures: list[float]):
    """Own successive launch attempts until a confirmed stop or permanent failure."""
    record = recorder.record
    launch = ""
    while True:
        with intent_lock():
            if launch and action(launch) == "stop":
                record("stopped", launch, failures=failures)
                return
            launch = secrets.token_hex(16)
            record("starting", launch, failures=failures)
        try:
            backend = take_lock("backend")
            if not backend:
                raise ValueError("Backend still active")
            with backend:
                renew_at = loopback.prepare(utc_now())
        except Exception:
            # Never forward certificate parsing diagnostics to the client or logs.
            reason = "Cannot prepare loopback TLS. Check locks, credentials and clock, then reset and start."
            record("failed", launch, reason=reason, failures=failures)
            return
        if action(launch) == "stop":
            record("stopped", launch, failures=failures)
            return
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
            code, detail = watch(proc, launch, failures, recorder, renew_at)
        requested = action(launch)
        if requested in ("restart", "renew"):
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


def watch(proc, launch, failures, recorder: Recorder, renew_at: datetime):
    """Track readiness and stop deadlines, returning the child exit code and failure detail."""
    start = time.monotonic()
    ready_at = deadline = None
    retry_renewal = start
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
                recorder.record("running", launch, failures=failures)
            elif now - start >= READY_TIMEOUT:
                timeout = True
                terminate_backend(proc, launch)
        elif now >= retry_renewal and utc_now() >= renew_at:
            try:
                request(launch, "renew")
            except OSError:
                # Keep supervising the existing launch during a transient write failure.
                retry_renewal = now + 5
        elif failures and now - ready_at >= STABLE_SECONDS:
            # Only continuously ready time earns a fresh budget. Outages never do.
            failures.clear()
            recorder.record("running", launch, failures=failures)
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
        with closing(Writer(Journal())) as writer:
            Recorder(writer, current).record("stopped", "", failures=failures)


def replace_journal(current: dict):
    """Require confirmed inactivity and exclusive ownership before journal replacement."""
    owner = take_lock("supervisor")
    if not owner:
        raise SystemExit("Supervisor active. Stop before journal replacement.")
    with owner:
        backend = take_lock("backend")
        if not backend:
            raise SystemExit("Backend active. Stop before journal replacement.")
        with backend:
            if state() != current or current["state"] != "stopped":
                raise SystemExit("Confirm stopped state before journal replacement.")

            def archive():
                """Retire the old generation's confirmations before publishing the new one."""
                current.pop("transition", None)
                current.pop("pending_transitions", None)
                current["history_incomplete"] = True
                write("state.json", current)

            try:
                backup = Journal().replace_damaged(archive)
            except (ValueError, OSError) as exc:
                raise SystemExit(str(exc)) from exc
            print(f"Replaced damaged journal. Retained {backup.name}. History incomplete.")


def control(cmd):
    """Route explicit operator intent to the live supervisor or repair an idle runtime."""
    current = state()
    status = current["state"]
    if cmd == "replace-journal":
        return replace_journal(current)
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
        request(current["launch"], cmd)
    elif cmd in ("start", "open"):
        if status == "failed":
            raise SystemExit(current["reason"])
        if cmd == "open" and status == "stopped":
            return
        if status in ("stopped", "new"):
            require_active(read("settings.json"))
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
                    # A detached venv launcher can give its interpreter a new
                    # Terminal window. Keep the whole launch windowless instead.
                    creationflags=sp.CREATE_NO_WINDOW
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
