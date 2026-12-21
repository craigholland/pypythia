"""Publish immutable, content-addressed synthetic Parquet datasets."""

import hashlib
import json
import os
import re
import stat
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory

ROWS = 65536


def verified_bytes(path: Path, version: str) -> bytes:
    """Verify the digest and return those exact bytes to prevent a second path read."""
    data = path.read_bytes()
    if hashlib.sha256(data).hexdigest() != version:
        raise ValueError("Dataset integrity check failed")
    return data


def load(path: Path, version: str):
    """Decode the verified column in file order for a CPU or GPU worker."""
    import pyarrow.parquet as pq

    # Decode the bytes we verified, even if the path is replaced during startup.
    return (
        pq.read_table(BytesIO(verified_bytes(path, version)), columns=["x"], use_threads=False)
        .column("x")
        .combine_chunks()
        .to_numpy()
    )


def manifest(version: str) -> dict[str, str]:
    """Derive the only permitted relative path from a canonical content digest."""
    if not isinstance(version, str) or not re.fullmatch("[0-9a-f]{64}", version):
        raise ValueError("Expected a SHA-256 dataset version")
    return {
        "version": version,
        "path": f"Published/{version}/sample.parquet",
        "sha256": version,
    }


def resolve(root: Path, version: str) -> Path:
    """Require the committed manifest, canonical locations and matching content."""
    expected = manifest(version)
    entry = root / "Manifests" / f"{version}.json"
    if json.loads(entry.read_text(encoding="utf8")) != expected:
        raise ValueError("Dataset manifest mismatch")
    path = root / expected["path"]
    if path.resolve() != path or entry.resolve() != entry:
        raise ValueError("Dataset location mismatch")
    verified_bytes(path, version)
    return path


def publish(root: Path, offset: int = 0) -> str:
    """Stage a synthetic range, verify it and expose the manifest last. Reject duplicates."""
    import polars as pl

    if not 0 <= offset <= 2**31 - 1:
        raise ValueError("Expected a non-negative 32-bit offset")
    with TemporaryDirectory(dir=root / "Staging") as staging:
        tmp = Path(staging) / "sample.parquet"
        data = pl.DataFrame({"x": pl.arange(offset, offset + ROWS, eager=True, dtype=pl.Int64)})
        data.write_parquet(tmp)
        with tmp.open("rb+") as f:
            os.fsync(f.fileno())
        version = hashlib.sha256(tmp.read_bytes()).hexdigest()
        if not pl.read_parquet(tmp).equals(data):
            raise ValueError("Staged dataset verification failed")
        metadata = manifest(version)
        record = Path(staging) / "manifest.json"
        with record.open("x", encoding="utf8") as f:
            json.dump(metadata, f)
            f.flush()
            os.fsync(f.fileno())
        final = root / metadata["path"]
        entry = root / "Manifests" / f"{version}.json"
        if entry.exists():
            raise FileExistsError("Dataset version already published")
        # Exclusive directory creation claims this version. Publish the manifest last.
        final.parent.mkdir()
        tmp.rename(final)
        final.chmod(stat.S_IREAD)
        verified_bytes(final, version)
        record.chmod(stat.S_IREAD)
        record.rename(entry)
        return version
