"""Compose a single backend for the supervisor's launch."""

import os
import sys
import traceback

from .adapters.native import contain, take_lock
from .adapters.paths import Storage
from .adapters.runtime import job_memory_limit_bytes, read, write
from .api.host import run
from .market_data import fixture
from .research_engine.engine import Engine


def main():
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
    flag = os.getenv("ENABLE_PYTHIA_CORE", "false").lower()
    if flag not in ("true", "false"):
        raise ValueError("ENABLE_PYTHIA_CORE must be true or false")
    storage = Storage.configured(settings)
    version = read("active.json")["version"]
    dataset = fixture.resolve(storage.datasets, version)
    engine = Engine(
        version, dataset, flag == "true", settings.get("worker_commands"), applied // 2**20
    )
    try:
        run(engine, settings)
    finally:
        engine.close()


if __name__ == "__main__":
    try:
        main()
    except (ValueError, ImportError, KeyError, FileNotFoundError) as exc:
        traceback.print_exc()
        write("rejection.json", {"launch": os.environ["PYPYTHIA_LAUNCH"], "reason": str(exc)})
        sys.exit(78)
