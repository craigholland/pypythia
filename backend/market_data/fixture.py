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
    from pyarrow import array, int64

    # Decode the bytes we verified, even if the path is replaced during startup.
    source = pq.ParquetFile(BytesIO(verified_bytes(path, version)))
    schema = source.schema_arrow
    if schema.names != ["x"] or schema.field(0).type != int64() or source.metadata.num_rows != ROWS:
        raise ValueError("Expected synthetic v1 with exactly 65536 Int64 x values")
    column = source.read(use_threads=False).column(0).combine_chunks()
    if column.null_count:
        raise ValueError("Null synthetic value")
    offset = column[0].as_py()
    if not 0 <= offset <= 2**31 - 1 or not column.equals(array(range(offset, offset + ROWS))):
        raise ValueError("Invalid synthetic range or row order")
    return column.to_numpy()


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
    load(path, version)
    return path


def publish(root: Path, offset: int = 0) -> str:
    """Stage a synthetic range, verify it and expose the manifest last. Reject duplicates."""
    import polars as pl

    if type(offset) is not int or not 0 <= offset <= 2**31 - 1:
        raise ValueError("Expected a non-negative 32-bit offset")
    for name in ("Staging", "Published", "Manifests"):
        _directory(root / name)
    with TemporaryDirectory(dir=root / "Staging") as staging:
        tmp = Path(staging) / "sample.parquet"
        data = pl.DataFrame({"x": pl.arange(offset, offset + ROWS, eager=True, dtype=pl.Int64)})
        data.write_parquet(tmp)
        with tmp.open("rb+") as f:
            os.fsync(f.fileno())
        version = hashlib.sha256(tmp.read_bytes()).hexdigest()
        load(tmp, version)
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
        # On Windows the kernel removes this exclusive claim when the process
        # exits, even on a hard kill. No wall clock or persisted PID is trusted.
        claim = root / "Staging" / f"{version}.publishing"
        flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_TEMPORARY
        with os.fdopen(os.open(claim, flags), "wb"):
            if os.path.lexists(entry):
                raise FileExistsError("Dataset version already published")
            _install(tmp, final, version)
            record.chmod(stat.S_IREAD)
            record.rename(entry)  # Windows rename refuses an existing destination.
        return version


def _directory(path: Path) -> None:
    """Exclude redirected storage and aliases before writing or recovering data."""
    info = path.lstat()
    if (
        not stat.S_ISDIR(info.st_mode)
        or path.resolve() != path
        or info.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT
    ):
        raise ValueError("Ambiguous dataset directory")


def _install(staged: Path, final: Path, version: str) -> None:
    """Resume only an empty directory or an exact, independently verified file.

    The caller holds the per-version claim and has checked for a committed
    manifest. Unknown contents remain untouched for operator inspection.
    """
    final.parent.mkdir(exist_ok=True)
    _directory(final.parent)
    entries = list(final.parent.iterdir())
    if not entries:
        staged.rename(final)
    elif len(entries) != 1 or entries[0].name != final.name:
        raise ValueError("Ambiguous dataset directory")
    info = final.lstat()
    if (
        not stat.S_ISREG(info.st_mode)
        or info.st_nlink != 1
        or info.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT
    ):
        raise ValueError("Ambiguous dataset file")
    load(final, version)
    final.chmod(stat.S_IREAD)
