"""Opt-in synthetic desktop rehearsal. Omit this file from ordinary test discovery."""

import json
import math
import os
import statistics
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
from datetime import datetime, timedelta
from uuid import uuid4

import psutil
import pytest
from test_live import cleanup, cli, wait_until
from test_live_backup import media as media
from test_live_storage import DB, manage
from test_live_windows import desktop
from test_live_workers import configure
from test_market_publication import CALENDAR, PLAN, monthly

from backend.adapters import exposure, runtime
from backend.adapters.rpc import channel, metadata
from backend.domain.market_access import ReadPolicy
from backend.exposure import maintain
from backend.market_publication import publish
from pythia_api.v1 import platform_pb2 as host
from pythia_api.v1 import platform_pb2_grpc as service

MODE = os.getenv("PYPYTHIA_REPLAY_TRIAL")
pytestmark = pytest.mark.skipif(
    os.getenv("PYPYTHIA_LIVE") != "1" or MODE not in ("visible", "preflight"),
    reason="requires explicit replay trial",
)


def quotes():
    start = datetime(2024, 1, 7, 17)
    for i in range(180200):
        if 158400 <= i < 158700:
            continue
        second = i - 1 if i >= 179940 and i % 2 else i
        when = start + timedelta(seconds=second)
        bid = 1000 + i % 97
        yield f"{when:%Y%m%d %H%M%S},1.{bid},1.{bid + 2},0\n"


def private_mib(pid):
    parent = psutil.Process(pid)
    return round(
        sum(p.memory_info().private for p in [parent, *parent.children(recursive=True)]) / 2**20, 1
    )


def percentiles(times):
    return [
        round(statistics.median(times), 2),
        round(sorted(times)[math.ceil(0.95 * len(times)) - 1], 2),
    ]


def diagnostics(platform, headers, diagnostic, proof, stop):
    # Each dispatch completes well inside the ordinary ten-second worker limit.
    pause = proof.with_suffix(".pause")
    trace = proof.with_suffix(".dispatch")
    jobs = []
    while not stop.is_set():
        job = host.Submission(submission_id=str(uuid4()), dataset=diagnostic, executor="quartz")
        pause.touch()
        try:
            work = platform.SubmitDiagnostic.future(job, metadata=headers, timeout=10)
            wait_until(
                lambda item=job: trace.exists() and item.submission_id in trace.read_text(),
                seconds=5,
            )
            jobs.append(job.submission_id)
            stop.wait(2)
            assert not work.done()
        finally:
            pause.unlink()
        assert work.result(timeout=5).worker_pid
    assert trace.read_text().split() == jobs
    return len(jobs)


def health(platform, headers, stop):
    samples = []
    while not stop.is_set():
        t = time.perf_counter()
        assert platform.GetHealth(host.Empty(), metadata=headers, timeout=3).backend_pid
        samples.append((time.perf_counter() - t) * 1000)
        stop.wait(0.25)
    return len(samples), percentiles(samples)


def stage(app, name, count):
    app.bars.clear()
    app.send("trial-" + name)
    seen = set()
    for _ in range(2):
        reply = app.wait("MOUNT", timeout=160)
        label = reply["label"]
        assert label not in seen
        seen.add(label)
        state = reply["state"]
        assert "failed" not in state, state
        native = [s["ms"] for s in app.bars if s["label"] == label]
        assert len(state["ms"]) == len(native) == count
        end = state.pop("ms")
        paint = state.pop("draw")
        result = {
            "stage": name,
            "primary": label == "main",
            "read": percentiles(native),
            "to_frames": percentiles(end),
            "after_commit": percentiles(paint),
            **state,
        }
        if name == "seek":
            result["prefix"] = [percentiles(end[i::3]) for i in range(3)]
        print("TRIAL", json.dumps(result), flush=True)
        assert state["missed"] == 0


def run(app, platform, headers, diagnostic, proof):
    visible = MODE == "visible"
    app.send("add")
    app.wait("MOUNT")
    initial = app.inspect(lambda s: s["subscriptions"] == 2)
    if visible:
        bindings = {w["display"] for w in initial["layout"]["windows"]}
        assert len(bindings) == 2 and None not in bindings
    stop = threading.Event()
    with ThreadPoolExecutor(2) as pool:
        busy = pool.submit(diagnostics, platform, headers, diagnostic, proof, stop)
        try:
            wait_until(proof.with_suffix(".dispatch").exists, seconds=6)
            response = pool.submit(health, platform, headers, stop)
            stage(app, "open", 1)
            app.send("inspect")
            frames = app.wait("DESKTOP")["frames"]
            assert len(frames) == 2 and all(w["visible"] == visible for w in frames)
            if visible:
                assert len({(w["x"], w["y"]) for w in frames}) == 2
            stage(app, "seek", 30 if visible else 3)
            stage(app, "warm", 11)
            before = private_mib(app.process.pid)
            stage(app, "run", 100 if visible else 7)
            after = private_mib(app.process.pid)
        finally:
            stop.set()
            jobs = busy.result(timeout=8)
        print(
            "TRIAL",
            json.dumps(dict(jobs=jobs, health=response.result(), private_mib=[before, after])),
            flush=True,
        )
    app.send("displays")
    app.send("save-layout")
    app.wait("SAVED")
    app.close()
    assert app.observations.count("open") == 1


def test_trial(tmp_path, media, monkeypatch):
    home = tmp_path / "source"
    monkeypatch.delenv("PYPYTHIA_RUNTIME")
    monkeypatch.setenv("PYPYTHIA_HOME", str(home))
    monkeypatch.setenv("WEBVIEW2_USER_DATA_FOLDER", str(home / "webview"))
    try:
        diagnostic = manage("init")
        maintain(media)
        media.rename(tmp_path / "offline")
        _, _, proof = configure(home / "Runtime", tmp_path, monkeypatch)
        cfg = runtime.read("settings.json")
        runtime.write(
            "settings.json",
            cfg | {"market_policy": asdict(ReadPolicy(PLAN.revision, *PLAN.periods))},
        )
        version = publish(PLAN, CALENDAR, [monthly(tmp_path, "202401", "".join(quotes()))])
        status = cli("start")
        headers = metadata() + (("x-pythia-launch", status["launch"]),)
        with channel(cfg["port"]) as conn, desktop() as app:
            run(app, service.PlatformStub(conn), headers, diagnostic, proof)
        assert cli("market", "catalog")[0]["entries"][0]["key"]["version"] == version
        assert cli("status")["backend_pid"] == status["backend_pid"]
        assert not exposure.snapshot().events
    finally:
        cleanup(home / "Runtime", DB)
