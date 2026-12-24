"""Publish verified version directories with one transaction and no mutable aliases."""

import hashlib
import json
import re
import stat
from pathlib import Path

import psycopg

from backend.adapters import maintenance, schema
from backend.adapters.backup_files import file_digest, ordinary
from backend.domain.market_bars import PERIOD_IDS


def _verify(folder: Path, raw: bytes) -> dict[Path, str]:
    """Require the exact file inventory and content, including each unique period."""
    ordinary(folder, directory=True)
    manifest = folder / "manifest.json"
    ordinary(manifest)
    if manifest.read_bytes() != raw:
        raise ValueError("Unexpected market manifest")
    meta = json.loads(raw)
    expected = {manifest: hashlib.sha256(raw).hexdigest()}
    directories = set()
    for entry in meta["files"]:
        key = entry["period_id"]
        name = entry["name"]
        if (
            key not in PERIOD_IDS
            or entry["access"] != key.split("-")[0]
            or not re.fullmatch(r"(bars|ticks)-[0-9]{6}\.parquet", name)
        ):
            raise ValueError("Invalid market partition identity")
        bounds = meta["periods"][key]
        path = folder / key / name
        if (
            path in expected
            or not bounds["start_us"] <= entry["start_us"] < entry["end_us"] <= bounds["end_us"]
        ):
            raise ValueError("Market file crosses a boundary")
        ordinary(path.parent, directory=True)
        ordinary(path)
        if file_digest(path) != entry["sha256"]:
            raise ValueError("Changed market file")
        expected[path] = entry["sha256"]
        directories.add(path.parent)
    actual = set(folder.iterdir())
    for directory in directories:
        actual.update(directory.iterdir())
    if actual != set(expected) | directories:
        raise ValueError("Unexpected market contents")
    return expected


def inventory(db, datasets: Path) -> dict[Path, str]:
    """Verify every registered version under the maintenance snapshot lock."""
    result = {}
    for version, instrument, revision, raw in db.execute(
        "SELECT version,instrument,revision,manifest FROM market_versions ORDER BY version"
    ):
        if hashlib.sha256(raw).hexdigest() != version:
            raise ValueError("Invalid catalog identity")
        meta = json.loads(raw)
        if meta["instrument"] != instrument or meta["revision"] != revision:
            raise ValueError("Market catalog conflicts with manifest")
        ordinary(datasets / "Markets", directory=True)
        result.update(_verify(datasets / "Markets" / version, raw))
    return result


def _insert(db, version: str, raw: bytes) -> None:
    """Make the catalog visible only after commit. A duplicate must match every byte."""
    meta = json.loads(raw)
    identity = (meta["instrument"], meta["revision"], raw)
    db.execute(
        "INSERT INTO market_versions (version,instrument,revision,manifest) VALUES (%s,%s,%s,%s) ON CONFLICT (version) DO NOTHING",
        (version, *identity),
    )
    if (
        db.execute(
            "SELECT instrument,revision,manifest FROM market_versions WHERE version=%s", (version,)
        ).fetchone()
        != identity
    ):
        raise ValueError("Conflicting market version")


def register(datasets: Path, stage: Path, raw: bytes) -> str:
    """Install on the same volume, then atomically register with the catalog lock held."""
    if stage.parent != datasets / "Staging" or not re.fullmatch("market-[a-f0-9]{32}", stage.name):
        raise ValueError("Expected a private publication stage")
    ordinary(stage.parent, directory=True)
    version = hashlib.sha256(raw).hexdigest()
    parent = datasets / "Markets"
    parent.mkdir(exist_ok=True)
    ordinary(parent, directory=True)
    target = parent / version
    staged = _verify(stage, raw)
    if target.exists():
        _verify(target, raw)
        # Only discard this attempt's verified duplicate, never the original.
        for path in staged:
            path.chmod(stat.S_IWRITE)
            path.unlink()
        for folder in {p.parent for p in staged if p.parent != stage}:
            folder.rmdir()
        stage.rmdir()
    else:
        stage.rename(target)
    with maintenance.administrator() as db, db.transaction() as transaction:
        schema.version(db, current=True)
        _verify(target, raw)
        _insert(db, version, raw)
    if transaction.status is not psycopg.Transaction.Status.COMMITTED:
        raise ValueError("Unconfirmed catalog transaction")
    return version
