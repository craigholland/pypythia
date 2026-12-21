"""Coordinate diagnostics and the lifetime of their executors."""

import threading
from concurrent.futures import Future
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
        # Only pool lifecycle writers serialize. Health and submissions never
        # need this lock, even while a process starts or drains its pipe.
        self.maintenance = threading.Lock()
        self.pending: dict[str, tuple[Diagnostic, Future]] = {}
        self.pending_lock = threading.Lock()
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
        with self.maintenance:
            self.pool.reconcile()

    def close(self):
        self.draining = True
        with self.maintenance:
            self.pool.close()
            self.provider.close()

    def worker_pids(self):
        cpu = [w.pid for w in self.pool.of_kind("cpu")]
        gpu = [w.pid for w in self.pool.of_kind("gpu")]
        return cpu, gpu

    def set_gpu(self, enabled: bool):
        with self.maintenance:
            if self.draining:
                raise Draining("Draining")
            active = [w for w in self.pool.workers if w.kind in {"gpu", "extension-gpu"}]
            if enabled and not active:
                try:
                    kinds = ["gpu"]
                    if "extension-gpu" in self.pool.commands:
                        kinds.append("extension-gpu")
                    self.pool.add(*kinds)
                except KeyError, ValueError, OSError:
                    raise ValueError(
                        "Check GPU worker commands, PYPYTHIA_GPU_PYTHON and CUDA"
                    ) from None
            elif not enabled and active:
                self.pool.remove(*active)

    def require_session(self, session: Session | None):
        if self.draining or (session is not None and session is not self.provider.active):
            raise Draining("Session unavailable")

    def submit(self, task: Diagnostic, session: Session | None = None, *, time_left=None):
        self.require_session(session)
        task.validate()
        if session is not None:
            if not 1 <= len(task.input_ref) <= 256:
                raise ValueError("Expected 1 to 256 opaque reference bytes")
            if task.executor not in session.features:
                raise PermissionError("Worker type was not negotiated")
        elif task.input_ref:
            raise PermissionError("Provider session required")
        result = self._submit_once(task, session, time_left)
        # Recheck each caller separately after waiting, including receipt replays.
        if session is not None:
            self.require_session(session)
        return result

    def _submit_once(self, task: Diagnostic, session: Session | None, time_left):
        # Claim before lookup so a delayed miss cannot race a completed submission.
        with self.pending_lock:
            pending = self.pending.get(task.key)
            if pending is None:
                future: Future = Future()
                self.pending[task.key] = task, future
        if pending is not None:
            original, shared = pending
            if task != original:
                # The first caller might itself be replaying incorrect inputs.
                saved = ledger.lookup(task)
                if saved is not None:
                    return saved
                raise ValueError("Submission ID already used for another request")
            # A gRPC call without a deadline can report a value above the OS limit.
            remaining = time_left() if time_left else None
            timeout = min(remaining, threading.TIMEOUT_MAX) if remaining is not None else None
            return shared.result(timeout=timeout)

        try:
            result = ledger.submit(task, self.dataset, lambda req: self.compute(req, session))
        except BaseException as exc:
            future.set_exception(exc)
            raise
        else:
            future.set_result(result)
            return result
        finally:
            with self.pending_lock:
                del self.pending[task.key]

    def compute(self, task: Diagnostic, session: Session | None):
        self.require_session(session)
        if task.executor.startswith("extension") and task.executor not in self.provider.features:
            raise RuntimeError("Required capability unavailable")
        return self.pool.compute(task.executor, task.key, task.input_ref)
