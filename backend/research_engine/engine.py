"""Coordinate diagnostic submissions without assuming a transport, driver or host."""

import threading
from collections.abc import Callable
from concurrent.futures import Future
from dataclasses import dataclass

from backend.domain.capacity import Capacity
from backend.domain.diagnostic import Caller, Diagnostic, Grant, Receipt, Stored
from backend.domain.errors import Draining
from backend.research_engine.contracts import Executors, Receipts


@dataclass(frozen=True)
class Status:
    """Application status for one active version. Storage and worker readiness can differ."""

    dataset: str
    database_ready: bool
    capacity: Capacity


class Engine:
    """Share in-flight work within one launch. Durable identity belongs to the store."""

    def __init__(self, dataset: str, receipts: Receipts, executors: Executors):
        """Bind the active version and capabilities without opening storage or starting workers."""
        self.dataset = dataset
        self.receipts = receipts
        self.executors = executors
        self.pending: dict[str, tuple[Diagnostic, Caller, Future[Receipt]]] = {}
        self.pending_lock = threading.Lock()
        self.draining = False

    def status(self) -> Status:
        """Report readiness independently of pending submissions or busy workers."""
        return Status(self.dataset, self.receipts.ready(), self.executors.capacity())

    def set_gpu(self, enabled: bool) -> None:
        """Request a change to GPU availability unless shutdown has begun."""
        self._require_current(None)
        self.executors.set_gpu(enabled)

    def _require_current(self, grant: Grant | None) -> Grant | None:
        """Reject a draining launch or a grant revoked since authentication."""
        active = self.executors.grant if grant is not None else None
        if self.draining or (grant is not None and grant is not active):
            raise Draining("Session unavailable")
        return active

    def _lookup(self, task: Diagnostic, caller: Caller) -> Receipt | None:
        """Validate every input against the committed binding, including on a writer race."""
        saved = self.receipts.lookup(task.key)
        return task.retry(saved, caller) if saved is not None else None

    def receipt(self, task: Diagnostic) -> Receipt | None:
        """Look up a client's exact request, never joining, creating or dispatching work.

        Returns:
            The original receipt, or None if no commit is visible.

        Raises:
            ValueError: The request is malformed or conflicts with the stored inputs.
            StorageFailure: Absence cannot be established.
        """
        self._require_current(None)
        task.validate()
        return self._lookup(task, task.caller(None))

    def submit(
        self,
        task: Diagnostic,
        grant: Grant | None = None,
        *,
        time_left: Callable[[], float | None] | None = None,
    ) -> Receipt:
        """Replay committed inputs or coordinate one computation for concurrent retries.

        Args:
            task: Immutable submission, including the original version on retries.
            grant: Negotiated authority for provider calls only.
            time_left: This caller's remaining seconds when joining existing work.

        Returns:
            The winning committed receipt, which can outlive a worker or active dataset.

        Raises:
            ValueError: Invalid inputs, changed binding or inactive fresh request.
            PermissionError: Reference or executor exceeds the caller's grant.
            TimeoutError: This caller's wait expired. Other callers continue.
            RuntimeError: Storage, session or executor unavailable. For CommitUncertain
                retry the same request to reconcile the durable outcome.
        """
        self._require_current(grant)
        task.validate()
        caller = task.caller(grant)
        result = self._submit_once(task, caller, grant, time_left)
        if grant is not None:
            self._require_current(grant)
        return result

    def _submit_once(
        self, task: Diagnostic, caller: Caller, grant: Grant | None, time_left
    ) -> Receipt:
        """Claim before lookup so a delayed miss cannot race a completed local submission."""
        with self.pending_lock:
            pending = self.pending.get(task.key)
            if pending is None:
                future: Future[Receipt] = Future()
                self.pending[task.key] = task, caller, future
        if pending is not None:
            original, owner, shared = pending
            if task != original or caller != owner:
                # The first caller might itself be replaying incorrect inputs.
                saved = self._lookup(task, caller)
                if saved is not None:
                    return saved
                raise ValueError("Submission ID already used for another request")
            remaining = time_left() if time_left else None
            timeout = min(remaining, threading.TIMEOUT_MAX) if remaining is not None else None
            return shared.result(timeout=timeout)

        try:
            result = self._lookup(task, caller)
            if result is None:
                task.require_active(self.dataset)
                active = self._require_current(grant)
                worker = self.executors.registry.get(task.executor)
                if grant is None and worker is not None and worker.provider:
                    active = self.executors.grant
                task.authorize_dispatch(worker, grant, active)
                computed = self.executors.compute(task)
                winner = self.receipts.commit(Stored(task, computed, caller))
                result = task.retry(winner, caller)
        except BaseException as exc:
            future.set_exception(exc)
            raise
        else:
            future.set_result(result)
            return result
        finally:
            with self.pending_lock:
                del self.pending[task.key]
