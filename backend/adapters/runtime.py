"""Per-user configuration and local diagnostic storage."""

import json
import os
import time
from pathlib import Path

from backend.adapters import paths

HERE = Path(__file__).resolve().parents[1]


def __getattr__(name: str) -> Path:
    """Resolve the legacy HOME export only when explicitly requested."""
    if name == "HOME":
        return paths.runtime_root()
    raise AttributeError(name)


def limit_threads() -> None:
    """Bound numerical thread pools before imports and inheritance by child workers."""
    for key in (
        "OMP_NUM_THREADS",
        "OPENBLAS_NUM_THREADS",
        "MKL_NUM_THREADS",
        "NUMEXPR_NUM_THREADS",
        "POLARS_MAX_THREADS",
        "ARROW_NUM_THREADS",
    ):
        os.environ[key] = "1"


def write(name, value):
    """Flush a replacement control file before publication, retrying brief Windows sharing errors."""
    p = paths.control(name)
    tmp = p.with_suffix("." + str(os.getpid()) + ".tmp")
    with tmp.open("w", encoding="utf8") as f:
        json.dump(value, f)
        f.flush()
        os.fsync(f.fileno())
    for _ in range(50):
        try:
            tmp.replace(p)
            return
        except PermissionError:
            time.sleep(0.01)
    tmp.replace(p)


def read(name):
    """Read a control snapshot, retrying transient access denial during atomic replacement."""
    path = paths.control(name)
    # Windows can briefly deny a reader while another process replaces state.
    for attempt in range(6):
        try:
            return json.loads(path.read_text(encoding="utf8"))
        except PermissionError:
            if attempt == 5:
                raise
            time.sleep(0.01)


def job_memory_limit_bytes(settings: dict) -> int:
    """Convert a bounded integer GiB setting to bytes, rejecting JSON booleans and fractions."""
    gib = settings.get("job_memory_limit_gib", 4)
    if type(gib) is not int or not 1 <= gib <= 1024:
        raise ValueError("job_memory_limit_gib must be a JSON integer from 1 to 1024")
    return gib * 1024**3


def event(name, /, **data):
    """Append timestamped, process-local diagnostic telemetry to the runtime log."""
    record = dict(at=time.time(), pid=os.getpid(), event=name, **data)
    with paths.log(f"{os.getpid()}.jsonl").open("a", encoding="utf8") as f:
        print(json.dumps(record), file=f, flush=True)


def connection(*, on_connect=None):
    """Open a local autocommit connection as the application role with bounded connect time."""
    import psycopg

    from backend.adapters import schema

    settings = read("settings.json")
    require_active(settings)
    db = psycopg.connect(
        host="127.0.0.1",
        port=settings["pgport"],
        dbname=schema.DATABASE,
        user=schema.APPLICATION,
        password=paths.credential("db.password").read_text().strip(),
        connect_timeout=3,
        autocommit=True,
    )
    try:
        if on_connect is not None:
            on_connect(db)
        schema.version(db, current=True)
        return db
    except BaseException:
        db.close()
        raise


def require_active(settings: dict):
    """Block writes to a legacy, incomplete or rolled-back runtime."""
    from backend.adapters import schema

    if settings.get("database") != schema.DATABASE or settings.get("phase") != "active":
        raise ValueError("Expected an active installation. Check migration status.")
