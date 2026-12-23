"""Publish the latest readings without accessing the control path or retaining history."""

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from threading import Event, Lock, Thread

from backend.adapters.counters import gpu_counter, job_counter, machine_counter
from backend.domain.telemetry import Sample, Telemetry


@contextmanager
def monitor(launch: str, limit: int, gpu: bool) -> Iterator[Callable[[], Telemetry]]:
    """Run one independent sampling loop per configured scope for this launch.

    Yields:
        A non-probing snapshot accessor. Failed reads keep their last good timestamp.
        Shutdown signals all loops without waiting on any blocked device call.
    """
    latest: dict[str, Sample | None] = {}
    guard = Lock()
    stopped = Event()

    def snapshot() -> Telemetry:
        """Return immutable values without exposing counter handles."""
        with guard:
            return Telemetry(launch, latest.get("machine"), latest.get("job"), latest.get("gpu"))

    def sample(scope: str, read: Callable[[], Sample | None]) -> None:
        """Keep slow or failed platform APIs off every other scope and the RPC pool."""
        while not stopped.is_set():
            try:
                value = read()
            except Exception:
                # Optional OS/driver counters may disappear during this launch.
                # Preserve age rather than attributing the failure to a worker.
                pass
            else:
                with guard:
                    if not stopped.is_set():
                        latest[scope] = value
            stopped.wait(1)

    readers: dict[str, Callable[[], Sample | None]] = {
        "machine": machine_counter(),
        "job": job_counter(limit),
    }
    if gpu:
        readers["gpu"] = gpu_counter
    try:
        for scope, read in readers.items():
            Thread(target=sample, args=(scope, read), name=f"sample-{scope}", daemon=True).start()
        yield snapshot
    finally:
        stopped.set()
