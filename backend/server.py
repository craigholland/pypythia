"""Compose a single backend for the supervisor's launch."""

import os
import sys
import time
import traceback
from contextlib import closing

from backend.adapters import ledger
from backend.adapters.history import Reader
from backend.adapters.journal import Journal, Writer, observed
from backend.adapters.native import contain, take_lock
from backend.adapters.paths import Storage
from backend.adapters.runtime import job_memory_limit_bytes, limit_threads, read, write
from backend.adapters.telemetry import monitor
from backend.api.host import run
from backend.exposure import mirroring
from backend.market_data import fixture
from backend.research_engine.engine import Engine
from backend.research_engine.exposure import Exposure
from backend.research_engine.market_access import MarketAccess
from backend.research_engine.market_reader import MarketReader
from backend.workers.host import Host


def _markets(storage: Storage, launch: str, history: Exposure) -> MarketReader | None:
    """Install the optional surface only for an explicitly approved local split."""
    from backend.adapters import exposure, market_store
    from backend.adapters.market_calendar import load_fx_calendar

    if market_store.policy() is None:
        return None
    calendar = load_fx_calendar()
    store = market_store.MarketStore(storage.datasets, calendar.identity)
    access = MarketAccess(
        "desktop",
        launch,
        calendar,
        market_store.policy,
        store.resolve,
        history,
        lambda: time.time_ns() // 1000,
        exposure.observed_us,
    )
    return MarketReader(access, store.catalog, store.open, market_store.CatalogRead)


def main():
    """Validate launch ownership, apply resource limits and compose one serving host."""
    limit_threads()
    lock = take_lock("backend")
    if not lock:
        raise ValueError("Another backend holds the runtime lock")
    # A delayed child from before an operator reset cannot take over a new launch.
    current = read("state.json")
    if current["state"] != "starting" or current["launch"] != os.environ["PYPYTHIA_LAUNCH"]:
        return
    settings = read("settings.json")
    applied = contain(job_memory_limit_bytes(settings))
    print(
        f"pid={os.getpid()} launch={current['launch']} job_memory_limit_bytes={applied}",
        flush=True,
    )
    with closing(Writer(Journal())) as writer:
        serve(current, settings, applied, writer)


def serve(current: dict, settings: dict, applied: int, writer: Writer):
    """Compose registered executors for one launch and drain them before the writer."""

    def observe(kind: str, worker_type: str):
        """Bind runtime observations to this launch without passing process details."""
        writer.publish(observed(kind, current["launch"], worker_type))

    flag = os.getenv("ENABLE_PYTHIA_CORE", "false").lower()
    if flag not in ("true", "false"):
        raise ValueError("ENABLE_PYTHIA_CORE must be true or false")
    storage = Storage.configured(settings)
    version = read("active.json")["version"]
    dataset = fixture.resolve(storage.datasets, version)
    host = Host(
        version, dataset, flag == "true", settings.get("provider"), applied // 2**20, observe
    )
    try:
        with (
            mirroring(settings, storage) as evidence,
            monitor(current["launch"], applied, bool(host.gpu_types)) as resources,
        ):
            history = Reader(writer.journal, writer.incomplete.is_set)
            markets = (
                _markets(storage, current["launch"], evidence)
                if "market_policy" in settings
                else None
            )
            run(
                Engine(version, ledger, host),
                host,
                settings,
                resources=resources,
                history=history,
                markets=markets,
            )
    finally:
        host.close()


if __name__ == "__main__":
    try:
        main()
    except (ValueError, ImportError, KeyError, FileNotFoundError) as exc:
        traceback.print_exc()
        write("rejection.json", {"launch": os.environ["PYPYTHIA_LAUNCH"], "reason": str(exc)})
        sys.exit(78)
