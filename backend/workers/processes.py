"""Windows process boundary. The host serializes worker requests and replacements."""

import os
import time
from collections import deque
from pathlib import Path

import psutil
import pywintypes

from ..adapters.provider import Session, bootstrap, negotiate, validate
from ..adapters.runtime import event
from .channel import Worker
from .launch import Child, registry


class Pool:
    def __init__(self, enabled: bool, version: str, location: Path, configured: object):
        self.commands = registry(enabled, configured)
        self.version = version
        self.location = location
        self.workers: list[Worker] = []
        self.losses: deque[float] = deque()
        self.next_cpu = 0

    def add(self, kind: str):
        if kind not in self.commands:
            raise ValueError("Unregistered worker type")
        self.workers.append(Worker(kind, self.commands[kind], self.version, self.location))

    def remove(self, worker: Worker):
        self.workers.remove(worker)
        worker.close()

    def of_kind(self, kind: str):
        return [w for w in self.workers if w.kind == kind and not w.retiring]

    def replace(self, worker):
        self.remove(worker)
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
            if not worker.healthy():
                self.replace(worker)

    def compute(self, executor: str, key: str, input_ref: bytes = b""):
        workers = [w for w in self.of_kind(executor) if w.available]
        if not workers:
            raise RuntimeError(f"{executor} is unavailable")
        worker = workers[self.next_cpu % len(workers)]
        if executor == "cpu":
            self.next_cpu += 1
        return worker.check(key, input_ref)

    def close(self):
        for worker in self.workers.copy():
            self.remove(worker)


class Provider:
    """Reject a bad initial deployment. After startup only dependent work waits."""

    STABLE_SECONDS = 60

    def __init__(self, dataset: str, commands: dict, memory_mib: int):
        self.dataset = dataset
        self.configured = {"extension", "extension-gpu"}.intersection(commands)
        self.memory_mib = memory_mib
        self.child: Child | None = None
        self.session: Session | None = None
        self.reason = "disabled"
        self.attempts = 0
        self.next_retry = 0.0
        self.ready_since: float | None = None

    @property
    def proc(self):
        child = self.child
        return child.proc if child else None

    @property
    def active(self) -> Session | None:
        # The callback can arrive between process death and the next poll.
        session = self.session
        proc = self.proc
        if session and proc and proc.poll() is None and session is self.session:
            return session
        return None

    @property
    def features(self) -> tuple[str, ...]:
        current = self.active
        return current.features if current else ()

    def start(self):
        exe = Path(os.getenv("PYPYTHIA_PROVIDER_PYTHON", ""))
        root = Path(os.getenv("PYPYTHIA_PROVIDER_ROOT", ""))
        if (
            not exe.is_absolute()
            or not exe.is_file()
            or exe.suffix.lower() != ".exe"
            or not root.is_absolute()
            or not root.is_dir()
        ):
            raise ValueError(
                "Provider required. Set PYPYTHIA_PROVIDER_ROOT and PYPYTHIA_PROVIDER_PYTHON."
            )
        data = bootstrap(self.dataset)
        try:
            self.child = Child(
                [str(exe), "-B", "-E", "-s", "-m", "pythia_core.provider"], provider_root=root
            )
            cap = negotiate(self.child.proc.stdin, data)
            session = validate(data, cap, self.configured, self.memory_mib)
            if self.child.proc.poll() is not None:
                raise ValueError("Provider exited during negotiation")
            self.session = session
            self.reason = "ready"
            self.ready_since = time.monotonic()
            event("provider_ready", child=self.child.proc.pid)
        except (OSError, psutil.Error, pywintypes.error) as exc:
            self.close()
            raise ValueError("Provider unavailable. Check installation and containment.") from exc
        except Exception:
            self.close()
            raise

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
            self.close()
            self.reason = "disconnected"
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
        self.session = None
        self.ready_since = None
        if self.child:
            self.child.terminate()
            self.child.close_pipes()
            self.child = None
