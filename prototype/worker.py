"""Only small work descriptors cross the process boundary."""

import os
import time

from common import HOME, event


def run(pipe, kind, extended, tests, executable):
    # spawn copies the parent's sys.path, even with a different interpreter.
    import sys
    from pathlib import Path

    env = Path(executable).resolve().parents[1]
    sys.path.insert(0, str(env / "Lib" / "site-packages"))
    import psutil

    proc = psutil.Process()
    proc.nice(psutil.BELOW_NORMAL_PRIORITY_CLASS)
    import numpy as np
    import pyarrow as pa
    from threadpoolctl import threadpool_info

    from market import load
    from research import score

    pa.set_cpu_count(1)
    pa.set_io_thread_count(1)
    started = time.perf_counter()
    data = load(HOME / "quotes-1.parquet")
    read_ms = round((time.perf_counter() - started) * 1000, 2)
    xp = np
    if kind == "gpu":
        import cupy as xp

        pool = xp.get_default_memory_pool()
        pool.set_limit(size=256 * 1024 * 1024)
        data = xp.asarray(data)
        info = xp.cuda.runtime.getDeviceProperties(0)
        # Identical values in 16 permutations. A reduction-order change can alter a near tie.
        rng = np.random.default_rng(42)
        values = rng.normal(size=65536)
        rows = np.stack([rng.permutation(values) for _ in range(16)])
        host = rows.sum(axis=1)
        device = xp.asnumpy(xp.asarray(rows).sum(axis=1))
        drift = float(np.max(np.abs(host - device)))
        rank_cpu = np.argsort(-host, kind="stable").tolist()
        rank_gpu = np.argsort(-device, kind="stable").tolist()
        event(
            "gpu_init",
            name=info["name"].decode(),
            pool=pool.total_bytes(),
            cuda=xp.cuda.runtime.runtimeGetVersion(),
            cupy=xp.__version__,
            float_delta=drift,
            tied_cpu=rank_cpu,
            tied_gpu=rank_gpu,
        )
    if extended:
        sys.path.insert(0, str(Path(os.environ["PROBE_PROVIDER"]).parent))
        import pythia_probe_extension as extension

        if extension.VERSION != 1:
            raise RuntimeError("worker extension version mismatch")
    info = {
        "pid": os.getpid(),
        "kind": kind,
        "read_ms": read_ms,
        "rows": len(data),
        "rss": proc.memory_info().rss,
        "threads": [i["num_threads"] for i in threadpool_info()],
        "extension": extended,
    }
    event("worker_ready", worker=info)
    pipe.send(info)
    while True:
        task = pipe.recv()
        if task is None:
            break
        ident, n, work, mode = task
        if tests and mode == "poison":
            os._exit(43)
        begin = time.perf_counter()
        value = score(data, n, work, xp)
        if mode == "extension":
            value = extension.apply(value)
        if tests and mode == "skew" and n % 4 == 0:
            time.sleep(0.14)
        if tests and mode == "paced" and (HOME / "pace").exists():
            time.sleep(0.28)
        pipe.send((ident, n, value, time.perf_counter() - begin))
        if pipe.recv() != "committed":
            break
    event("worker_drain", kind=kind)
