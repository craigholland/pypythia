"""Publish immutable, versioned synthetic input. Callers must never edit published paths."""

import os
import stat
import time


def publish(root, version, incomplete=False):
    import numpy as np
    import polars as pl

    target = root / f"quotes-{version}.parquet"
    temp = root / f"quotes-{version}.{os.getpid()}.part"
    start = time.perf_counter()
    frame = pl.DataFrame(
        {"x": np.random.default_rng(version).integers(1, 1000, size=1048576, dtype=np.int64)}
    )
    frame.write_parquet(temp, compression="uncompressed", row_group_size=65536)
    if incomplete:
        return temp
    # On Windows, rename to an existing name fails even when it is writable.
    with temp.open("rb+") as f:
        os.fsync(f.fileno())
    try:
        temp.rename(target)
    except FileExistsError:
        temp.unlink()
        raise
    target.chmod(stat.S_IREAD)
    return {
        "rows": frame.height,
        "bytes": target.stat().st_size,
        "seconds": time.perf_counter() - start,
    }


def load(path):
    import pyarrow.parquet as pq

    values = (
        pq.read_table(path, columns=["x"], use_threads=False, memory_map=True)
        .column("x")
        .combine_chunks()
        .to_numpy()
    )
    values.flags.writeable = False
    return values
