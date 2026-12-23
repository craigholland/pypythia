"""Windows process boundary. Each worker reserves its own pipe."""

import threading
import time
from collections import Counter
from collections.abc import Callable
from concurrent.futures import CancelledError, Future, ThreadPoolExecutor
from pathlib import Path

import psutil
import pywintypes

from backend.adapters.provider import Session, bootstrap, negotiate, validate
from backend.adapters.runtime import event
from backend.domain.errors import Unavailable
from backend.workers.channel import Worker
from backend.workers.launch import Child, Registry
from backend.workers.recovery import Recovery

type Observe = Callable[[str, str], None]


def ignore(kind: str, worker_type: str) -> None:
    """Allow isolated worker hosts to run without a journal."""


class Pool:
    """One lifecycle writer. Health and dispatch only take the short inventory lock."""

    def __init__(self, version: str, location: Path, registry: Registry, observe: Observe = ignore):
        """Register commands and initialize independent replacement budgets without launching workers."""
        self.observe = observe
        self.types = registry.types
        self.commands = registry.commands
        self.version = version
        self.location = location
        self.workers: list[Worker] = []
        self.lock = threading.Lock()
        self.targets: Counter[str] = Counter()
        self.recovery = {kind: Recovery() for kind in self.commands}
        self.starters = ThreadPoolExecutor(max_workers=len(self.commands))
        self.starting: dict[str, tuple[Future[Worker], threading.Event]] = {}
        self.next_cpu = 0

    def add(self, *kinds: str):
        """Prepare workers before publishing targets together, retaining existing cooldowns."""
        if any(kind not in self.commands for kind in kinds):
            raise ValueError("Unregistered worker type")
        ready = []
        try:
            for kind in kinds:
                # Re-enabling a GPU must not bypass its cooldown.
                if not self.recovery[kind].retry_at:
                    ready.append(self._launch(kind))
        except Exception:
            for worker in ready:
                worker.close()
            raise
        with self.lock:
            self.targets.update(kinds)
            self.workers.extend(ready)

    def _launch(self, kind: str, cancel: threading.Event | None = None) -> Worker:
        """Use the same declaration for startup, replacement and cooldown probes."""
        return Worker(
            kind,
            self.commands[kind],
            self.version,
            self.location,
            accepts_input_ref=self.types[kind].accepts_input_ref,
            cancel=cancel,
        )

    def _detach(self, workers: list[Worker]):
        """Invalidate old snapshots and remove workers while holding the inventory lock."""
        # Caller holds the inventory lock. Invalidate earlier dispatch snapshots.
        for worker in workers:
            worker.closing = True
            self.workers.remove(worker)

    def _cancel_start(self, kind: str) -> bool:
        """Report a failed start even when release wins the race with polling."""
        if kind not in self.starting:
            return False
        future, cancel = self.starting.pop(kind)
        cancel.set()
        try:
            ready = future.result()
        except CancelledError:
            return False
        except Exception:
            return True
        return ready.close()  # Readiness raced the cancellation.

    def disable(self, *kinds: str):
        """Cancel starts and drain a type without erasing losses observed during release."""
        with self.lock:
            for kind in kinds:
                self.targets.pop(kind, None)
            workers = [w for w in self.workers if w.kind in kinds]
            self._detach(workers)
        # Disabled types are hidden from readers. Retain any losses that the
        # next poll would have seen, without charging an intentional release.
        for kind in kinds:
            if self._cancel_start(kind):
                self._charge(kind, startup=True)
        for worker in workers:
            if worker.close():
                self._charge(worker.kind, startup=False)

    def of_kind(self, kind: str):
        """Snapshot workers of one type excluding pipes already marked for retirement."""
        with self.lock:
            return [w for w in self.workers if w.kind == kind and not w.retiring]

    def inventory(self):
        """Snapshot target PIDs and recovery delays without waiting for an exchange."""
        with self.lock:
            now = time.monotonic()
            pids: dict[str, list[int]] = {k: [] for k in self.targets}
            for worker in self.workers:
                if not worker.retiring:
                    pids[worker.kind].append(worker.pid)
            issues = []
            for kind, count in self.targets.items():
                if len(pids[kind]) < count:
                    budget = self.recovery[kind]
                    reason = budget.reason or "Starting replacement"
                    issues.append((kind, reason, budget.remaining(now), bool(pids[kind])))
            return pids, issues

    def _charge(self, kind: str, *, startup: bool):
        """Publish each charged loss once and signal entry into cooldown separately."""
        budget = self.recovery[kind]
        exhausted = bool(budget.retry_at)
        budget.lost(time.monotonic(), startup=startup)
        self.observe("worker_lost", kind)
        if budget.retry_at and not exhausted:
            self.observe("worker_unavailable", kind)

    def _lost(self, kind: str, worker: Worker | None):
        """Charge one failure and retire the whole type if its rolling budget is exhausted."""
        budget = self.recovery[kind]
        with self.lock:
            self._charge(kind, startup=worker is None)
            # Exhaustion applies to the whole type, even if a sibling survived.
            removed = [
                w for w in self.workers if w.kind == kind and (budget.retry_at or w is worker)
            ]
            self._detach(removed)
        if budget.retry_at:
            self._cancel_start(kind)
        for item in removed:
            item.close()
        event("worker_lost", kind=kind, child=worker.pid if worker else 0, reason=budget.reason)

    def reconcile(self):
        """Poll existing workers and refill deficits without blocking on child startup."""
        for worker in self.workers.copy():
            if not worker.closing and not worker.healthy():
                self._lost(worker.kind, worker)

        for kind, target in self.targets.items():
            self._refill(kind, target)

    def _refill(self, kind: str, target: int):
        """Collect completed starts and schedule eligible replacements within the target count."""
        budget = self.recovery[kind]
        if kind in self.starting:
            future, _ = self.starting[kind]
            if not future.done():
                return
            del self.starting[kind]
            try:
                ready = future.result()
            except Exception:
                self._lost(kind, None)
                return
            with self.lock:
                self.workers.append(ready)
                budget.ready()
            self.observe("worker_recovered", kind)

        # One start per type at a time, including a single probe after exhaustion.
        # Count retiring pipes until the next poll has disposed of them.
        if sum(w.kind == kind for w in self.workers) >= target or budget.remaining(
            time.monotonic()
        ):
            return
        cancel = threading.Event()
        future = self.starters.submit(self._launch, kind, cancel)
        self.starting[kind] = future, cancel

    def compute(self, executor: str, key: str, input_ref: bytes = b""):
        """Try free matching pipes until one accepts the command. Never replay a started exchange."""
        workers = self.of_kind(executor)
        if executor == "cpu" and workers:
            with self.lock:
                start = self.next_cpu % len(workers)
                self.next_cpu += 1
            workers = workers[start:] + workers[:start]
        # A snapshot is only a hint. The pipe owner decides whether we can
        # reserve it. Never try another worker once an exchange has started.
        for worker in workers:
            try:
                return worker.check(key, input_ref)
            except Unavailable:
                continue
        with self.lock:
            if executor in self.targets:
                budget = self.recovery[executor]
                if budget.reason:
                    seconds = budget.remaining(time.monotonic())
                    action = f"Retry in {seconds}s" if seconds else "Wait for replacement readiness"
                    raise RuntimeError(f"{executor} is unavailable. {budget.reason}. {action}.")
        raise RuntimeError(f"{executor} is unavailable")

    def close(self):
        """Release targeted processes and wait for the startup executor to finish."""
        self.disable(*self.targets)
        self.starters.shutdown()


class Provider:
    """Reject a bad initial deployment. After startup only dependent work waits."""

    STABLE_SECONDS = 60

    def __init__(self, dataset: str, registry: Registry, observe: Observe = ignore):
        """Capture required worker kinds and initialize the independent provider retry budget."""
        self.observe = observe
        self.dataset = dataset
        self.launch = registry.provider
        self.configured = {k: v for k, v in registry.types.items() if v.provider}
        self.child: Child | None = None
        self.session: Session | None = None
        self.reason = "disabled"
        self.attempts = 0
        self.next_retry = 0.0
        self.ready_since: float | None = None

    @property
    def proc(self):
        """Current launcher handle, absent between attempts or when disabled."""
        child = self.child
        return child.proc if child else None

    @property
    def active(self) -> Session | None:
        """Return the negotiated session only while its particular child is still live."""
        # The callback can arrive between process death and the next poll.
        session = self.session
        proc = self.proc
        if session and proc and proc.poll() is None and session is self.session:
            return session
        return None

    @property
    def features(self) -> tuple[str, ...]:
        """Report negotiated worker types or an empty tuple during provider loss."""
        current = self.active
        return current.features if current else ()

    def start(self):
        """Launch an isolated provider and publish its session only after authenticated negotiation."""
        if self.launch is None:
            raise ValueError("Provider required. Configure provider in settings.json")
        data = bootstrap(self.dataset)
        try:
            self.child = Child(self.launch.command, provider_root=self.launch.directory)
            cap = negotiate(self.child.proc.stdin, data)
            session = validate(data, cap, self.configured, self.launch.identity)
            if self.child.proc.poll() is not None:
                raise ValueError("Provider exited during negotiation")
            self.session = session
            self.reason = "ready"
            self.ready_since = time.monotonic()
            self.observe("provider_ready", "")
            event("provider_ready", child=self.child.proc.pid)
        except (OSError, psutil.Error, pywintypes.error) as exc:
            self.close()
            raise ValueError("Provider unavailable. Check installation and containment.") from exc
        except Exception:
            self.close()
            raise

    def poll(self):
        """Detect loss and advance bounded backoff. Only sustained readiness resets the budget."""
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
            self.observe("provider_lost", "")
            event("provider_lost")
            return
        if time.monotonic() < self.next_retry:
            return
        if self.attempts >= 3:
            if self.reason != "provider retries exhausted":
                self.reason = "provider retries exhausted"
                self.observe("provider_unavailable", "")
            return
        self.attempts += 1
        try:
            self.start()
        except (ValueError, OSError, KeyError) as exc:
            self.reason = str(exc)
            self.next_retry = time.monotonic() + 2**self.attempts
            event("provider_retry_failed", attempt=self.attempts)

    def close(self):
        """Revoke the session before stopping its process tree and closing pipes."""
        self.session = None
        self.ready_since = None
        if self.child:
            self.child.terminate()
            self.child.close_pipes()
            self.child = None
