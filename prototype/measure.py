"""Conservative local observations. End-to-end rates include polling and durable commits."""

import statistics
import subprocess as sp
import sys
import time

import psutil

from common import HOME, call, connection, read
from verify import (
    cli,
    configure,
    events,
    finish,
    kill,
    processes,
    record,
    run,
    status,
    stop,
    submit,
    until,
)


def benchmark(count, mode="cpu"):
    configure(count)
    t = time.perf_counter()
    d = cli("start")
    boot = time.perf_counter() - t
    procs = [psutil.Process(pid) for pid in processes(d)]

    def rss():
        return sum(p.memory_info().rss for p in procs) / 1048576

    def cpu():
        return sum(sum(p.cpu_times()[:2]) for p in procs)

    initial = rss()
    base = cpu()
    started = time.perf_counter()
    key = submit("speed" + str(count) + mode, 96, 210, mode)
    samples = []
    while True:
        samples.append(rss())
        if run(key)["state"] == "done":
            break
        time.sleep(0.06)
    elapsed = time.perf_counter() - started
    busy = (cpu() - base) / elapsed
    result = finish(key)
    order = [e["n"] for e in events() if e.get("run") == key and e["event"] == "batch"]
    assert len(order) == 96
    assert all(w["threads"] == [1] for w in d["workers"])
    record(
        "P17",
        job=key,
        mode=mode,
        workers=count,
        pid=d["pid"],
        boot=boot,
        seconds=elapsed,
        rate=96 / elapsed,
        cpu_cores=busy,
        host_pct=100 * busy / psutil.cpu_count(),
        initial_mib=initial,
        median_mib=statistics.median(samples),
        peak_mib=max(samples),
        score=result["score"],
        head=order[:8],
        metadata=d["workers"],
    )
    stop()
    return result["ranking"], order


def speed():
    a, one = benchmark(1)
    b, _two = benchmark(2)
    c, _four = benchmark(4)
    skew, other = benchmark(2, "skew")
    assert a == b == c == skew and one != other
    record("ranking", batches=len(a), identical=True, different_order=True)


def gpu_stats():
    x = sp.check_output(
        ["nvidia-smi", "--query-gpu=utilization.gpu,memory.used", "--format=csv,noheader,nounits"],
        text=True,
    )
    return list(map(int, x.strip().split(",")))


def gpu():
    configure(2)
    d = cli("start")
    t = time.time()
    before = gpu_stats()
    assert before[0] < 75 and before[1] < 24000
    enabled = call("gpu-on", timeout=30)
    started = time.time() - t
    pid = next(x["pid"] for x in enabled["workers"] if x["kind"] == "gpu")
    key = submit("gpu", 72, 300, "gpu")
    cpu = submit("gpu-ref", 72, 300)
    samples = []
    while run(key)["state"] != "done" and time.time() - t < 60:
        samples.append(gpu_stats())
        time.sleep(0.09)
    x = finish(key)
    y = finish(cpu)
    assert x["ranking"] == y["ranking"]
    job = submit("during", 180, 300)
    until(lambda: run(job)["done"] >= 3)
    n = run(job)["done"]
    held = gpu_stats()
    call("gpu-off")
    until(lambda: not psutil.pid_exists(pid))
    time.sleep(0.7)
    released = gpu_stats()
    m = run(job)["done"]
    assert m > n and m < 180 and status()["pid"] == d["pid"]
    new = call("gpu-on", timeout=30)
    next_pid = next(i["pid"] for i in new["workers"] if i["kind"] == "gpu")
    assert next_pid != pid
    z = finish(submit("gpu-again", 72, 300, "gpu"))
    assert x["ranking"] == z["ranking"]
    call("gpu-off")
    until(lambda: not psutil.pid_exists(next_pid))
    finish(job)
    record(
        "P19 P20 P21",
        backend=d["pid"],
        gpu_pids=[pid, next_pid],
        launch=started,
        score=x["score"],
        ranking_equal=True,
        before=before,
        samples=samples,
        held=held,
        released=released,
        cpu_progress=[n, m],
        device=[e for e in events() if e["event"] == "gpu_init" and e["at"] >= t],
    )
    stop()


def gpu_loss():
    """Kill a busy GPU worker without interrupting the backend or CPU reference."""
    usage, memory = gpu_stats()
    assert usage < 75 and memory < 24000
    configure(2)
    cli("start")
    try:
        d = call("gpu-on", timeout=30)
        first = next(w["pid"] for w in d["workers"] if w["kind"] == "gpu")
        cpu = submit("control", 72, 300)
        key = submit("gpu-loss", 72, 300, "gpu")
        with connection() as db:
            until(
                lambda: db.execute(
                    "SELECT n FROM batches WHERE run_id=%s AND owner=%s AND n>=2", (key, first)
                ).fetchone()
            )
        kill(d, first)
        item = finish(key)
        new = status()
        second = next(w["pid"] for w in new["workers"] if w["kind"] == "gpu")
        assert new["pid"] == d["pid"] and second != first
        assert finish(cpu)["ranking"] == item["ranking"]
        assert all(w in new["workers"] for w in d["workers"] if w["kind"] == "cpu")
        record(
            "gpu-loss",
            backend=d["pid"],
            lost=first,
            replacement=second,
            key=key,
            attempts=item["attempts"],
            completed=item["done"],
            score=item["score"],
        )
    finally:
        call("gpu-off")
        stop()


def storage():
    import hashlib
    import stat

    from market import load, publish

    path = HOME / "quotes-1.parquet"
    version = int(time.time())
    part = publish(HOME, version, incomplete=True)
    assert part.is_file() and not (HOME / f"quotes-{version}.parquet").exists()
    part.unlink()
    made = publish(HOME, version)
    copy = HOME / f"quotes-{version}.parquet"

    def digest():
        return hashlib.sha256(path.read_bytes()).hexdigest()

    original = digest()
    vals = load(path)
    assert not vals.flags.writeable
    with path.open("rb"):
        assert len(load(path)) == 1048576
        try:
            with path.open("rb+"):
                pass
        except PermissionError:
            pass
        else:
            raise AssertionError("expected accidental write protection")
    try:
        publish(HOME, version)
    except FileExistsError:
        pass
    else:
        raise AssertionError("version replaced")
    # Prove this account can clear the read-only bit on a disposable second version.
    copy.chmod(stat.S_IWRITE)
    with copy.open("rb+"):
        pass
    copy.chmod(stat.S_IREAD)
    assert original == digest()
    ms = []
    for _ in range(8):
        start = time.perf_counter()
        assert len(load(path)) == 1048576
        ms.append(1000 * (time.perf_counter() - start))
    record(
        "parquet",
        bytes=path.stat().st_size,
        median_ms=statistics.median(ms),
        published=made,
        partial_visibility=False,
        write_denied=True,
        owner_can_clear=True,
        hash=original,
    )
    from provision import pgctl

    query = "SELECT id,n,result,committed FROM runs JOIN batches ON runs.id=batches.run_id ORDER BY id,n"
    with connection() as c:
        state = c.execute(query).fetchall()
        flags = [c.execute("show " + v).fetchone()[0] for v in ["fsync", "synchronous_commit"]]
    assert state and flags == ["on", "on"]
    pgctl("stop")
    pgctl("start")
    with connection() as c:
        assert state == c.execute(query).fetchall()
    record(
        "P26",
        flags=flags,
        rows=len(state),
        committed=sum(i[2] is not None for i in state),
        same=True,
    )


if __name__ == "__main__":
    assert __debug__ and read("settings.json")["tests"]
    for suite in sys.argv[1:]:
        {"speed": speed, "storage": storage, "gpu": gpu, "gpu-loss": gpu_loss}[suite]()
