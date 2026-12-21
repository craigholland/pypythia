"""Windows process boundary. The host serializes worker requests and replacements."""

import json
import os
import queue
import secrets
import subprocess as sp
import sys
import threading
import time
from collections import deque
from pathlib import Path

import grpc
import psutil

from pythia_api.v1 import platform_pb2 as pb
from pythia_api.v1 import platform_pb2_grpc as api

from ..adapters.rpc import MAJOR, channel, metadata
from ..adapters.runtime import HERE, event, read


def environment(enabled: bool):
    env = os.environ.copy()
    if enabled:
        root = Path(env["PYPYTHIA_PROVIDER_ROOT"]).resolve(strict=True)
        env["PYTHONPATH"] = str(root)
    else:
        env.pop("PYTHONPATH", None)
    return env


def end(proc):
    if proc.poll() is None:
        # A Windows virtual environment can launch a second Python process.
        # End that child too, even when the backend stays up after a timeout.
        try:
            parent = psutil.Process(proc.pid)
            for child in parent.children():
                try:
                    child.kill()
                except psutil.NoSuchProcess:
                    pass
        except psutil.NoSuchProcess:
            pass
        proc.terminate()
    proc.wait(timeout=4)


class Worker:
    def __init__(self, kind: str, enabled: bool, version: str, location: Path):
        self.kind = kind
        self.replies: queue.Queue[str] = queue.Queue()
        exe = sys.executable
        if kind == "gpu":
            exe = os.environ["PYPYTHIA_GPU_PYTHON"]
        self.proc = sp.Popen(
            [
                exe,
                "-B",
                "-m",
                "backend.worker",
                kind,
                "enabled" if enabled else "disabled",
                version,
                str(location),
            ],
            stdin=sp.PIPE,
            stdout=sp.PIPE,
            text=True,
            cwd=HERE.parent,
            env=environment(enabled),
        )
        threading.Thread(target=self._read, daemon=True).start()
        try:
            self.pid = int(self.receive(20))
        except (ValueError, OSError, RuntimeError) as exc:
            self.close()
            raise ValueError(
                f"{kind} worker startup failed. Inspect backend.log and worker dependencies."
            ) from exc
        event("worker_started", kind=kind, child=self.pid)

    def _read(self):
        assert self.proc.stdout is not None
        try:
            for line in self.proc.stdout:
                self.replies.put(line)
        finally:
            self.replies.put("")

    def receive(self, timeout):
        try:
            line = self.replies.get(timeout=timeout)
        except queue.Empty as exc:
            raise RuntimeError("Worker timeout") from exc
        if not line:
            raise RuntimeError("Worker disconnected")
        return json.loads(line)

    def check(self, extension):
        assert self.proc.stdin is not None
        print("extension" if extension else "check", file=self.proc.stdin, flush=True)
        return tuple(self.receive(10))

    def close(self):
        if self.proc.stdin:
            try:
                self.proc.stdin.close()
                self.proc.wait(timeout=1)
            except OSError, sp.TimeoutExpired:
                pass
        end(self.proc)


class Pool:
    def __init__(self, enabled: bool, version: str, location: Path):
        self.enabled = enabled
        self.version = version
        self.location = location
        self.workers: list[Worker] = []
        self.losses: deque[float] = deque()
        self.next_cpu = 0

    def add(self, kind: str):
        self.workers.append(Worker(kind, self.enabled, self.version, self.location))

    def of_kind(self, kind: str):
        return [w for w in self.workers if w.kind == kind]

    def replace(self, worker):
        worker.close()
        self.workers.remove(worker)
        now = time.monotonic()
        while self.losses and self.losses[0] < now - 60:
            self.losses.popleft()
        self.losses.append(now)
        event("worker_lost", child=worker.pid)
        if len(self.losses) > 3:
            raise ValueError("Worker recovery limit exceeded. Inspect backend.log.")
        self.add(worker.kind)

    def reconcile(self):
        for worker in self.workers.copy():
            if worker.proc.poll() is not None:
                self.replace(worker)

    def compute(self, executor: str):
        kind = "gpu" if executor.endswith("gpu") else "cpu"
        workers = self.of_kind(kind)
        if not workers:
            raise RuntimeError(f"{kind} is unavailable")
        worker = workers[self.next_cpu % len(workers)]
        if kind == "cpu":
            self.next_cpu += 1
        try:
            return worker.check(executor.startswith("extension"))
        except OSError, RuntimeError:
            end(worker.proc)
            raise RuntimeError("Worker interrupted. Retry the saved request.") from None

    def close(self):
        for worker in self.workers:
            worker.close()


class Provider:
    """Reject a bad initial deployment. After startup only dependent work waits."""

    STABLE_SECONDS = 60

    def __init__(self):
        self.proc = None
        self.features: list[str] = []
        self.reason = "disabled"
        self.attempts = 0
        self.next_retry = 0.0
        self.ready_since: float | None = None

    def start(self):
        exe = os.environ.get("PYPYTHIA_PROVIDER_PYTHON", "")
        root = os.getenv("PYPYTHIA_PROVIDER_ROOT")
        if not Path(exe).is_file() or not root or not Path(root).is_dir():
            raise ValueError(
                "Provider required. Set PYPYTHIA_PROVIDER_ROOT and PYPYTHIA_PROVIDER_PYTHON."
            )
        instance = secrets.token_hex(12)
        self.proc = sp.Popen(
            [exe, "-B", "-m", "pythia_core.provider"],
            cwd=HERE.parent,
            stdin=sp.DEVNULL,
            env=environment(True) | {"PYPYTHIA_INSTANCE": instance},
        )
        with channel(read("settings.json")["extport"]) as conn:
            stub = api.ProviderStub(conn)
            try:
                cap = stub.GetCapabilities(
                    pb.Empty(), metadata=metadata("provider.token"), timeout=4, wait_for_ready=True
                )
            except grpc.RpcError as exc:
                self.close()
                raise ValueError(
                    "Provider unavailable. Check installation and backend.log."
                ) from exc
        if (
            cap.instance != instance
            or cap.contract_major != MAJOR
            or "extension" not in cap.features
        ):
            self.close()
            raise ValueError("Incompatible provider version, instance or capabilities")
        self.features = list(cap.features)
        self.reason = "ready"
        self.ready_since = time.monotonic()
        event("provider_ready", child=self.proc.pid)

    def poll(self):
        if self.proc is not None and self.proc.poll() is None:
            if (
                self.ready_since is not None
                and time.monotonic() - self.ready_since >= self.STABLE_SECONDS
            ):
                self.attempts = 0
                self.ready_since = None
            return
        if self.proc is not None:
            self.ready_since = None
            self.features = []
            self.reason = "disconnected"
            self.proc = None
            self.next_retry = time.monotonic() + 1
            event("provider_lost")
            return
        if time.monotonic() < self.next_retry:
            return
        if self.attempts >= 3:
            self.reason = "provider retries exhausted"
            return
        self.attempts += 1
        try:
            self.start()
        except (ValueError, OSError, KeyError) as exc:
            self.reason = str(exc)
            self.next_retry = time.monotonic() + 2**self.attempts
            event("provider_retry_failed", attempt=self.attempts)

    def close(self):
        self.ready_since = None
        if self.proc:
            end(self.proc)
            self.proc = None
        self.features = []
