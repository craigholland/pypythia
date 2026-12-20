"""On-demand per-user launcher. The supervisor alone restarts failed backends."""

import json
import os
import subprocess as sp
import sys
import time
from collections import deque

from common import HERE, HOME, call, event, read, write
from native import take_lock


def supervise():
    lock = take_lock("supervisor")
    if not lock:
        return
    event("supervisor_start", source=os.getenv("PROBE_LAUNCH_SOURCE", "interactive"))
    write("supervisor.json", {"pid": os.getpid()})
    failures = deque()
    previous_exit = ""
    while True:
        issued = time.time()
        proc = sp.Popen(
            [sys.executable, "-B", str(HERE / "backend.py")],
            cwd=HERE,
            env=os.environ | {"PROBE_PREVIOUS_EXIT": previous_exit},
            creationflags=sp.CREATE_NO_WINDOW,
            stdin=sp.DEVNULL,
        )
        event("backend_launch", child=proc.pid)
        code = proc.wait()
        try:
            intent = read("intent.json")
        except FileNotFoundError:
            intent = {}
        if intent.get("time", 0) >= issued:
            event("intentional_exit", reason=intent["action"], code=code)
            if intent["action"] == "stop":
                break
            previous_exit = ""
            continue
        event("backend_exit", code=code)
        previous_exit = f"exit {code} observed at {time.time():.3f} UTC epoch seconds"
        now = time.monotonic()
        while failures and failures[0] < now - 60:
            failures.popleft()
        failures.append(now)
        if code == 78 or len(failures) > 3:
            reason = (
                "startup rejected"
                if code == 78
                else "restart limit reached (4 failures within 60 s)"
            )
            if code == 78 and (HOME / "rejection.json").is_file():
                detail = read("rejection.json")
                if detail["at"] >= issued:
                    reason += " - " + detail["reason"]
            write(
                "failed.json",
                {
                    "reason": reason,
                    "code": code,
                    "action": "Check diagnostic.log and settings, then run lifecycle.py reset",
                },
            )
            event("failed", reason=reason)
            break
        time.sleep(0.4 * 2 ** (len(failures) - 1))
    event("supervisor_stop")


def ensure():
    if (HOME / "failed.json").exists():
        raise SystemExit(str(read("failed.json")))
    # Short bootstrap process. A losing contender simply waits for the winner.
    with (HOME / "diagnostic.log").open("a") as out:
        sp.Popen(
            [sys.executable, "-B", str(HERE / "lifecycle.py"), "supervise"],
            stdin=sp.DEVNULL,
            stdout=out,
            stderr=out,
            cwd=HERE,
            creationflags=sp.DETACHED_PROCESS
            | sp.CREATE_NEW_PROCESS_GROUP
            | sp.CREATE_BREAKAWAY_FROM_JOB,
            close_fds=True,
        )
    import grpc

    deadline = time.monotonic() + 35
    while time.monotonic() < deadline:
        if (HOME / "failed.json").exists():
            raise SystemExit(str(read("failed.json")))
        try:
            snapshot = call(timeout=0.6)
            if snapshot["extension"] != (
                os.getenv("ENABLE_PYTHIA_CORE", "false").lower() == "true"
            ):
                raise SystemExit(
                    "Deployment mismatch. Explicitly stop before switching configuration."
                )
            return snapshot
        except grpc.RpcError:
            time.sleep(0.12)
    raise SystemExit("Readiness timeout. Check diagnostic.log.")


if __name__ == "__main__":
    cmd = sys.argv[1]
    if cmd == "supervise":
        supervise()
    elif cmd == "reset":
        lock = take_lock("supervisor")
        if not lock:
            raise SystemExit("Supervisor still active")
        (HOME / "failed.json").unlink(missing_ok=True)
    elif cmd == "ensure":
        print(json.dumps(ensure()))
    else:
        raise SystemExit("expected ensure, supervise or reset")
