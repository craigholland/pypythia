"""Compose the permanent record independently of the operational journal and read path."""

from collections.abc import Iterator
from contextlib import contextmanager, suppress
from pathlib import Path
from threading import Event, Thread

from backend.adapters import exposure, maintenance, runtime
from backend.adapters.exposure_mirror import Mirror
from backend.adapters.paths import Storage, runtime_root
from backend.domain.errors import ExposureFailure
from backend.domain.exposure import Checkpoint
from backend.research_engine.exposure import Exposure


def maintain(root: Path | None) -> Checkpoint:
    """Enroll once or reconcile a stopped installation without replacing any evidence.

    Args:
        root: Existing independent backup parent for first enrollment. Omit for sync.

    Raises:
        ExposureFailure: Keep the existing binding and retry sync after correcting the fault.
    """
    with maintenance.exclusive(runtime_root()):
        settings = runtime.read("settings.json")
        storage = Storage.configured(settings)
        if root is not None:
            if "exposure_mirror" in settings or exposure.snapshot().checkpoint is not None:
                raise ExposureFailure("Cannot replace an enrolled independent record")
            settings["exposure_mirror"] = Mirror.create(root, storage, settings["runtime_id"])
            runtime.write("settings.json", settings)
        if "exposure_mirror" not in settings:
            raise ExposureFailure("No independent exposure record configured")
        service = Exposure(exposure, Mirror.enrolled(settings, storage))
        marker = service.reconcile().checkpoint
        if marker is None:
            raise ExposureFailure("Missing independent checkpoint")
        return marker


@contextmanager
def mirroring(settings: dict, storage: Storage, interval: float = 60) -> Iterator[Exposure]:
    """Retry pending history after launch and reconnection, off all client threads."""
    try:
        mirror = Mirror.enrolled(settings, storage) if "exposure_mirror" in settings else None
    except KeyError, ValueError, TypeError:
        with suppress(OSError):
            runtime.event("exposure_mirror", available=False)
        mirror = None
    service = Exposure(exposure, mirror)
    if mirror is None:
        yield service
        return
    stop = Event()

    def sync() -> None:
        """Log availability transitions only. An outage leaves local events intact."""
        available = True
        while not stop.is_set():
            try:
                service.reconcile()
                confirmed = True
            except ExposureFailure:
                confirmed = False
            if available != confirmed:
                with suppress(OSError):
                    runtime.event("exposure_mirror", available=confirmed)
                available = confirmed
            stop.wait(interval)

    worker = Thread(target=sync, name="exposure-sync", daemon=True)
    worker.start()
    try:
        yield service
    finally:
        stop.set()
        worker.join(timeout=0.2)
