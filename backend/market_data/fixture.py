"""A single immutable synthetic fixture outside the checkout."""

import hashlib
import os
import stat
from pathlib import Path


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def publish(root: Path) -> str:
    import polars as pl

    tmp = root / "sample.part"
    final = root / "sample.parquet"
    if final.exists():
        raise FileExistsError(final)
    pl.DataFrame({"x": pl.arange(0, 65536, eager=True, dtype=pl.Int64)}).write_parquet(tmp)
    with tmp.open("rb+") as f:
        os.fsync(f.fileno())
    version = digest(tmp)
    tmp.rename(final)
    final.chmod(stat.S_IREAD)
    (root / "dataset").write_text(version, encoding="ascii")
    return version


def load(root: Path, version: str):
    import pyarrow.parquet as pq

    path = root / "sample.parquet"
    if digest(path) != version:
        raise ValueError("Dataset integrity check failed")
    return (
        pq.read_table(path, columns=["x"], use_threads=False)
        .column("x")
        .combine_chunks()
        .to_numpy()
    )
