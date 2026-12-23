"""Coordinate stopped-runtime maintenance and local, pre-DDL database recovery copies."""

import hashlib
import json
import os
import subprocess
from contextlib import ExitStack, contextmanager
from pathlib import Path
from uuid import uuid4

import psycopg

from backend.adapters import schema
from backend.adapters.native import take_lock
from backend.adapters.paths import Storage, runtime_root
from backend.adapters.runtime import connection, read, require_active


def load(path: Path):
    """Read one UTF-8 control file without changing the process runtime selection."""
    return json.loads(path.read_text(encoding="utf8"))


@contextmanager
def exclusive(root: Path):
    """Keep both launch locks through validation and writes, in supervisor order."""
    with ExitStack() as locks:
        for name in ("supervisor", "backend", "catalog"):
            lock = take_lock(name, root)
            if not lock:
                raise ValueError("Stop the runtime and wait for both locks.")
            locks.enter_context(lock)
        state = root / "State/state.json"
        status = load(state)["state"] if state.exists() else "new"
        if status not in {"new", "stopped"}:
            raise ValueError("Confirm a stopped runtime before maintenance.")
        yield status


@contextmanager
def catalog_write():
    """Serialize publication and selection with maintenance even while the backend is running."""
    guard = take_lock("catalog")
    if not guard:
        raise ValueError("Another storage operation is in progress")
    with guard, connection():
        yield Storage.configured(read("settings.json"))


@contextmanager
def administrator(root: Path | None = None, *, legacy=False):
    """Confirm the configured storage and the live postmaster before touching any data."""
    root = root or runtime_root()
    cfg = load(root / "Config/settings.json")
    storage = Storage.configured(cfg, root)
    if (legacy and ("phase" in cfg or "database" in cfg)) or (
        not legacy and cfg.get("database") != schema.DATABASE
    ):
        raise ValueError("Unexpected database generation")
    if (storage.data / "pythia.id").read_text() != cfg["cluster_id"]:
        raise ValueError("Wrong cluster marker")
    with psycopg.connect(
        host="127.0.0.1",
        port=cfg["pgport"],
        dbname="research" if legacy else schema.DATABASE,
        user="pythia_admin",
        password=(root / "Credentials/admin.password").read_text(),
        connect_timeout=3,
        autocommit=True,
    ) as db:
        location = db.execute("SHOW data_directory").fetchone()
        if not location or Path(location[0]).resolve(strict=True) != storage.data:
            raise ValueError("Wrong live cluster")
        yield db


def backup(db):
    """Write and fully decode a fresh custom archive under the protected runtime before DDL."""
    cfg = read("settings.json")
    directory = Path(cfg["bin"])
    archive = runtime_root() / "State" / f"pre-upgrade-{uuid4().hex}.dump"
    environment = {k: v for k, v in os.environ.items() if not k.upper().startswith("PG")}
    environment["PGPASSWORD"] = db.info.password
    subprocess.run(
        [
            directory / "pg_dump.exe",
            "-w",
            "-Fc",
            "-h",
            "127.0.0.1",
            "-p",
            str(db.info.port),
            "-U",
            db.info.user,
            "-f",
            archive,
            schema.DATABASE,
        ],
        check=True,
        env=environment,
        timeout=300,
    )
    subprocess.run(
        [directory / "pg_restore.exe", "-f", os.devnull, archive],
        check=True,
        timeout=300,
        env={k: v for k, v in environment.items() if k != "PGPASSWORD"},
    )
    with archive.open("rb") as source:
        digest = hashlib.file_digest(source, "sha256").hexdigest()
    archive.with_suffix(".sha256").write_text(digest, encoding="ascii")


def upgrade():
    """Run pending SQL only after locks, compatibility checks and a verified database backup."""
    with exclusive(runtime_root()), administrator() as db:
        require_active(read("settings.json"))
        if schema.version(db) < len(schema.STEPS):
            with db.transaction():
                db.execute("LOCK TABLE diagnostics IN SHARE MODE NOWAIT")
                backup(db)
                schema.apply(db)
