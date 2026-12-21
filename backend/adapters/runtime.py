"""Per-user configuration and local diagnostic storage."""

import json
import os
import time
from pathlib import Path

from . import paths

HERE = Path(__file__).resolve().parents[1]
HOME = paths.runtime_root()  # v1 import compatibility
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
    gib = settings.get("job_memory_limit_gib", 4)
    if type(gib) is not int or not 1 <= gib <= 1024:
        raise ValueError("job_memory_limit_gib must be a JSON integer from 1 to 1024")
    return gib * 1024**3


def event(name, /, **data):
    record = dict(at=time.time(), pid=os.getpid(), event=name, **data)
    with paths.log(f"{os.getpid()}.jsonl").open("a", encoding="utf8") as f:
        print(json.dumps(record), file=f, flush=True)


def connection():
    import psycopg

    return psycopg.connect(
        host="127.0.0.1",
        port=read("settings.json")["pgport"],
        dbname="research",
        user="pythia",
        password=paths.credential("db.password").read_text().strip(),
        connect_timeout=3,
        autocommit=True,
    )
