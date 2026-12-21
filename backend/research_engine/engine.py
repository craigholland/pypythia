"""Coordinate diagnostics and the lifetime of their executors."""

import threading
from pathlib import Path

from ..adapters import ledger
from ..domain.diagnostic import Diagnostic
from ..workers.processes import Pool, Provider


class Draining(RuntimeError):
    """The host has stopped accepting changes."""


class Engine:
    def __init__(self, dataset: str, location: Path, enabled: bool):
        self.dataset = dataset
        self.enabled = enabled
        self.pool = Pool(enabled, dataset, location)
        self.provider = Provider()
        self.lock = threading.Lock()
        self.draining = False

    def start(self, count: int):
        if not isinstance(count, int) or not 1 <= count <= 4:
            raise ValueError("Configure one to four CPU workers")
        if self.enabled:
            self.provider.start()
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
            active = self.pool.of_kind("gpu")
            if enabled and not active:
                try:
                    self.pool.add("gpu")
                except KeyError, ValueError, OSError:
                    raise ValueError("Check PYPYTHIA_GPU_PYTHON and CUDA") from None
            elif not enabled and active:
                active[0].close()
                self.pool.workers.remove(active[0])

    def submit(self, task: Diagnostic):
        task.validate()
        return ledger.submit(task, self.dataset, self.compute)

    def compute(self, executor):
        with self.lock:
            if self.draining:
                raise Draining("Draining")
            if executor.startswith("extension") and executor not in self.provider.features:
                raise RuntimeError("Required capability unavailable")
            return self.pool.compute(executor)
