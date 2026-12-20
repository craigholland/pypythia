"""Single scheduler. Only typed, bounded synthetic tasks are accepted."""

import multiprocessing as mp
import os
import re
import subprocess as sp
import sys
import threading
import time
import traceback
from collections import deque
from pathlib import Path

import worker
from common import HERE, HOME, call, event, read, serve, write
from native import contain, session_state, take_lock
from research import select_task
from store import Store


def require_file(name):
    path = Path(os.environ.get(name, "")).resolve()
    if not path.is_file():
        raise ValueError(f"{name} missing. Check provider configuration.")
    return path


class Backend:
    def __init__(self):
        self.lock = threading.Lock()
        self.intent = ""
        self.workers = []
        self.provider = None
        self.last = None
        self.replacements = deque()
        self.started = time.monotonic()
        self.last_session = ""
        self.locked_since = None
        self.gpu = False

    def prepare(self):
        self.cfg = read("settings.json")
        self.count = self.cfg["workers"]
        if not 1 <= self.count <= 4:
            raise ValueError("workers must be between 1 and 4")
        self.tests = self.cfg["tests"]
        setting = os.getenv("ENABLE_PYTHIA_CORE", "false").lower()
        if setting not in ("true", "false"):
            raise ValueError("ENABLE_PYTHIA_CORE must be true or false")
        self.ext = setting == "true"
        if self.ext:
            python = require_file("PROBE_PROVIDER_PYTHON")
            program = require_file("PROBE_PROVIDER")
            self.provider = sp.Popen([python, "-B", program], cwd=HERE, stdin=sp.DEVNULL)
            import grpc

            for _ in range(50):
                if self.provider.poll() is not None:
                    raise ValueError("provider terminated before handshake")
                try:
                    self.cap = call("capabilities", port=self.cfg["extport"], timeout=0.4)
                    if (
                        self.cap.get("version") != 1
                        or self.cap.get("pid") != self.provider.pid
                        and not self.cap.get("launcher") == self.provider.pid
                    ):
                        raise ValueError("incompatible provider version or process")
                    break
                except grpc.RpcError:
                    time.sleep(0.1)
            else:
                raise ValueError("provider unavailable")
        self.store = Store()
        if previous := os.getenv("PROBE_PREVIOUS_EXIT"):
            self.store.log("unexpected_exit", previous)
        self.observe()
        for _ in range(self.count):
            self.spawn("cpu")
        if (HOME / "gpu.json").exists() and read("gpu.json"):
            self.spawn("gpu")
            self.gpu = True
        self.server = serve(self.request, self.cfg["port"])
        event(
            "ready",
            elapsed=time.monotonic() - self.started,
            recovered=self.store.recovered,
            enabled=self.ext,
        )
        self.store.log("backend_ready", f"{os.getpid()} reclaimed {self.store.recovered} batches")

    def spawn(self, kind):
        start = time.monotonic()
        executable = sys.executable
        if kind == "gpu":
            executable = str(require_file("PROBE_GPU_PYTHON"))
        elif self.ext:
            executable = str(require_file("PROBE_PROVIDER_PYTHON"))
        main, child = mp.Pipe()
        proc = mp.Process(
            target=worker.run,
            args=(child, kind, self.ext and kind == "cpu", self.tests, executable),
        )
        mp.set_executable(executable)
        try:
            proc.start()
        finally:
            mp.set_executable(sys.executable)
        child.close()
        try:
            if not main.poll(20):
                raise ValueError(f"{kind} startup timeout")
            info = main.recv()
        except (EOFError, OSError, ValueError) as e:
            if proc.is_alive():
                proc.kill()
            proc.join(3)
            main.close()
            raise ValueError(
                f"{kind} worker unavailable. Check environment and extension version."
            ) from e
        self.workers.append({"proc": proc, "pipe": main, "info": info, "task": None})
        event("spawn", elapsed=time.monotonic() - start, kind=kind, child=info["pid"])

    def retire(self, w):
        p = w["proc"]
        if p.is_alive():
            try:
                w["pipe"].send(None)
            except BrokenPipeError, OSError:
                pass
        p.join(2)
        if p.is_alive():
            p.kill()
            p.join(2)
        w["pipe"].close()
        self.workers.remove(w)
        p.close()

    def fault(self, stage, ident):
        if self.tests and (HOME / "fault.json").exists():
            fault = read("fault.json")
            if (
                stage == "locked"
                and (HOME / "lock-case.json").exists()
                and time.time() > read("lock-case.json")["expire"]
            ):
                return
            if fault == [stage, ident]:
                (HOME / "fault.json").unlink()
                event("injected_exit", stage=stage, run=ident)
                os._exit(62)

    def observe(self):
        state = session_state()
        if state != self.last_session:
            event("session", status=state)
            self.store.log("session", state)
            self.locked_since = time.time() if state == "locked" else None
            self.last_session = state
        if self.locked_since and time.time() - self.locked_since > 6:
            self.fault("locked", "")

    def request(self, r):
        with self.lock:
            if self.intent:
                raise ValueError("backend is draining")
            act = r.action
            key = r.run_id
            if act == "submit":
                if (
                    not re.fullmatch("[a-zA-Z0-9_-]{1,60}", key)
                    or not 1 <= r.batches <= 2000
                    or not 1 <= r.work <= 600
                ):
                    raise ValueError("invalid id, batch count or work")
                modes = (
                    ["", "cpu"]
                    + (["extension"] if self.ext else [])
                    + (["gpu"] if self.gpu else [])
                )
                if self.tests:
                    modes += ["skew", "poison", "paced"]
                if r.mode not in modes:
                    raise ValueError("unavailable mode")
                if self.store.submit(key, r.batches, r.work, r.mode):
                    self.fault("accepted", key)
            elif act in ["pause", "resume", "cancel"]:
                self.store.state(
                    key, {"pause": "paused", "resume": "active", "cancel": "cancelled"}[act]
                )
            elif act in ("stop", "restart"):
                write("intent.json", {"action": act, "time": time.time()})
                self.intent = act
            elif act == "gpu-on" and not self.gpu:
                if not any(w["info"]["kind"] == "gpu" for w in self.workers):
                    self.spawn("gpu")
                self.gpu = True
                write("gpu.json", True)
            elif act == "gpu-off":
                self.gpu = False
                write("gpu.json", False)
            elif act not in ("status", "gpu-on", "history"):
                raise ValueError("unknown action")
            data = {
                "pid": os.getpid(),
                "supervisor": read("supervisor.json")["pid"],
                "extension": self.ext,
                "gpu": self.gpu,
                "workers": [w["info"] for w in self.workers],
                "runs": self.store.snapshot(key),
            }
            if act == "history":
                data["events"] = self.store.sql(
                    "SELECT at::text,event,details FROM history ORDER BY at DESC LIMIT 30"
                ).fetchall()
            return data

    def tick(self):
        if self.provider and self.provider.poll() is not None:
            raise RuntimeError("provider exited")
        self.observe()
        for w in self.workers.copy():
            pipe = w["pipe"]
            pid = w["info"]["pid"]
            kind = w["info"]["kind"]
            if w.get("disconnected") or not w["proc"].is_alive():
                if w["task"]:
                    self.store.lost(*w["task"])
                event("lost", child=pid, task=w["task"])
                self.store.log("worker_exit", f"worker {pid}, batch {w['task']}")
                self.retire(w)
                if not self.intent and (kind == "cpu" or self.gpu):
                    now = time.monotonic()
                    while self.replacements and self.replacements[0] < now - 60:
                        self.replacements.popleft()
                    if len(self.replacements) >= 5:
                        raise ValueError(
                            "worker restart budget exceeded, inspect recent workload failures"
                        )
                    self.replacements.append(now)
                    self.spawn(kind)
                continue
            if w["task"]:
                try:
                    # On Windows, PeekNamedPipe can fail before the process handle signals.
                    if not pipe.poll():
                        continue
                    ident, n, result, elapsed = pipe.recv()
                except EOFError, OSError:
                    w["disconnected"] = True
                    continue
                if (ident, n) != w["task"]:
                    raise ValueError("wrong batch returned")
                self.fault("calculated", ident)
                self.store.finish(ident, n, result, pid, self.fault)
                self.fault("committed", ident)
                event(
                    "batch",
                    run=ident,
                    n=n,
                    child=pid,
                    kind=kind,
                    elapsed=elapsed,
                    session=self.last_session,
                )
                w["task"] = None
                try:
                    pipe.send("committed")
                except OSError:
                    w["disconnected"] = True
                    continue
            if self.intent or (kind == "gpu" and not self.gpu):
                self.retire(w)
                continue
            choices = self.store.next_for_each()
            if not self.ext:
                choices = [item for item in choices if item[2] != "extension"]
            task = select_task(choices, self.last, kind)
            if task:
                ident, n, mode, work = task
                self.store.assign(ident, n, pid)
                w["task"] = (ident, n)
                self.last = ident
                try:
                    pipe.send((ident, n, work, mode))
                except OSError:
                    w["disconnected"] = True

    def run(self):
        self.prepare()
        while self.workers:
            with self.lock:
                self.tick()
            time.sleep(0.008 if any(w["task"] for w in self.workers) else 0.1)
        self.server.stop(1).wait()
        self.store.log("drained", self.intent)
        event("drained", action=self.intent)


def main():
    lock = take_lock("backend")
    if not lock:
        return 78
    contain()
    event("boot")
    backend = Backend()
    try:
        backend.run()
    except Exception as exc:  # noqa: BLE001 - report fatal startup failures to the supervisor.
        traceback.print_exc()
        event("exception", category=type(exc).__name__)
        if isinstance(exc, (ValueError, ImportError, KeyError, FileNotFoundError)):
            write("rejection.json", {"reason": str(exc), "at": time.time()})
            return 78
        return 1
    finally:
        for w in backend.workers.copy():
            backend.retire(w)
        if backend.provider is not None and backend.provider.poll() is None:
            backend.provider.terminate()
            backend.provider.wait(3)
    return 0


if __name__ == "__main__":
    sys.exit(main())
