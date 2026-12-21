"""Coordinate diagnostics and the lifetime of their executors."""

import threading
from pathlib import Path

from ..adapters import ledger
from ..domain.diagnostic import Diagnostic
from ..workers.processes import Pool, Provider


class Draining(RuntimeError):
    """The host has stopped accepting changes."""


class Engine:
    def __init__(self, dataset: str, location: Path, enabled: bool, configured: object = None):
        self.dataset = dataset
        self.enabled = enabled
        self.pool = Pool(enabled, dataset, location, configured)
        self.provider = Provider()
        self.lock = threading.Lock()
        self.draining = False

    def start(self, count: int):
        if not isinstance(count, int) or not 1 <= count <= 4:
            raise ValueError("Configure one to four CPU workers")
        if self.enabled:
            self.provider.start()
            self.pool.add("extension")
        for _ in range(count):
            self.pool.add("cpu")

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

    def submit(self, task: Diagnostic):
        task.validate()
        return ledger.submit(task, self.dataset, self.compute)

    def compute(self, executor: str, key: str):
        with self.lock:
            if self.draining:
                raise Draining("Draining")
            if executor.startswith("extension") and executor not in self.provider.features:
                raise RuntimeError("Required capability unavailable")
            return self.pool.compute(executor, key)
