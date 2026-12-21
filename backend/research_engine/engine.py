"""Coordinate diagnostics and the lifetime of their executors."""

import threading
from pathlib import Path

from ..adapters import ledger
from ..adapters.provider import Session
from ..domain.diagnostic import Diagnostic
from ..workers.processes import Pool, Provider


class Draining(RuntimeError):
    """The host has stopped accepting changes."""


class Engine:
    def __init__(
        self, dataset: str, location: Path, enabled: bool, configured: object, memory_mib: int
    ):
        self.dataset = dataset
        self.enabled = enabled
        self.pool = Pool(enabled, dataset, location, configured)
        self.provider = Provider(dataset, self.pool.commands, memory_mib)
        self.lock = threading.Lock()
        self.draining = False

    def start(self, count: int):
        if not isinstance(count, int) or not 1 <= count <= 4:
            raise ValueError("Configure one to four CPU workers")
        for _ in range(count):
            self.pool.add("cpu")
        if self.enabled:
            self.pool.add("extension")
            self.provider.start()

    def poll(self):
        if self.enabled:
            self.provider.poll()
        with self.lock:
            self.pool.reconcile()

    def close(self):
        self.pool.close()
        self.provider.close()

    def worker_pids(self):
        with self.lock:
            cpu = [w.pid for w in self.pool.of_kind("cpu")]
            gpu = [w.pid for w in self.pool.of_kind("gpu")]
        return cpu, gpu

    def set_gpu(self, enabled: bool):
        with self.lock:
            if self.draining:
                raise Draining("Draining")
            active = [w for w in self.pool.workers if w.kind in {"gpu", "extension-gpu"}]
            if enabled and not active:
                try:
                    self.pool.add("gpu")
                    if "extension-gpu" in self.pool.commands:
                        self.pool.add("extension-gpu")
                except KeyError, ValueError, OSError:
                    for worker in self.pool.of_kind("gpu"):
                        self.pool.remove(worker)
                    raise ValueError(
                        "Check GPU worker commands, PYPYTHIA_GPU_PYTHON and CUDA"
                    ) from None
            elif not enabled and active:
                for worker in active:
                    self.pool.remove(worker)

    def require_session(self, session: Session | None):
        if self.draining or (session is not None and session is not self.provider.active):
            raise Draining("Session unavailable")

    def submit(self, task: Diagnostic, session: Session | None = None):
        self.require_session(session)
        task.validate()
        if session is not None:
            if not 1 <= len(task.input_ref) <= 256:
                raise ValueError("Expected 1 to 256 opaque reference bytes")
            if task.executor not in session.features:
                raise PermissionError("Worker type was not negotiated")
        elif task.input_ref:
            raise PermissionError("Provider session required")
        result = ledger.submit(task, self.dataset, lambda request: self.compute(request, session))
        # A replay can wait behind another transaction without invoking compute.
        if session is not None:
            self.require_session(session)
        return result

    def compute(self, task: Diagnostic, session: Session | None):
        with self.lock:
            self.require_session(session)
            if (
                task.executor.startswith("extension")
                and task.executor not in self.provider.features
            ):
                raise RuntimeError("Required capability unavailable")
            return self.pool.compute(task.executor, task.key, task.input_ref)
