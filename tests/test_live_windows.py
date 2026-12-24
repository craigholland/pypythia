"""Exercise real hidden WebViews on the connected Windows topology."""

import json
import os
import queue
import subprocess
import threading
import time
from contextlib import contextmanager

import pytest
from test_live import BIN, cli
from test_live import live as live

pytestmark = pytest.mark.skipif(os.getenv("PYPYTHIA_LIVE") != "1", reason="isolated Windows only")


class Desktop:
    def __init__(self, process):
        self.process = process
        self.events = queue.Queue()
        self.observations = []
        self.mounts = []
        self.bars = []
        threading.Thread(target=self.read, daemon=True).start()

    def read(self):
        for line in self.process.stdout:
            self.events.put(line.rstrip())
        self.events.put("EXIT")

    def send(self, command):
        print(command, file=self.process.stdin, flush=True)

    def wait(self, expected, timeout=15):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            line = self.events.get(timeout=timeout)
            event, _, data = line.partition(" ")
            if event == "OBSERVE":
                self.observations.append(data)
            elif event == "MOUNT":
                self.mounts.append(json.loads(data))
            elif event == "BARS":
                self.bars.append(json.loads(data))
            if event == expected:
                if event == "EXIT":
                    assert self.process.wait(timeout=5) == 0
                return json.loads(data) if data else None
            assert event not in ("EXIT", "SMOKE_ERROR"), line
        raise AssertionError(expected)

    def inspect(self, predicate=lambda _: True, retry=None):
        end = time.monotonic() + 12
        while True:
            self.send("inspect")
            status = self.wait("DESKTOP")
            assert self.observations[0] == "open" and self.observations.count("open") == 1
            assert set(self.observations) <= {"open", "status"}
            assert all(not w["visible"] for w in status["frames"])
            if predicate(status):
                return status
            assert time.monotonic() < end, status
            if retry:
                self.send(retry)
            time.sleep(0.12)

    def close(self):
        self.send("close")
        self.wait("EXIT")


@contextmanager
def desktop():
    with subprocess.Popen(
        [BIN.with_name("pythia-desktop.exe")],
        env=os.environ | {"PYPYTHIA_SMOKE": "windows"},
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
        encoding="utf8",
    ) as process:
        app = Desktop(process)
        try:
            app.wait("MOUNT")
            yield app
        finally:
            if process.poll() is None:
                process.kill()
                process.wait(timeout=10)


def sections(status):
    return [w["section"] for w in status["layout"]["windows"]]


def frames(status):
    return sorted(status["frames"], key=lambda w: w["id"])


def test_windows_resume_without_restarting_or_stopping_work(live):
    started = cli("start")
    with desktop() as app:
        initial = app.inspect()
        assert sections(initial) == ["Overview"] and not initial["layout"]["dirty"]
        screens = initial["layout"]["displays"]
        first = next((s for s in screens if s["primary"] and s["usable"]), None)
        if first:
            assert initial["layout"]["windows"][0]["display"] == first["name"]
        app.send("markets")
        app.inspect(lambda s: sections(s) == ["Markets"], "markets")
        app.send("add")
        app.wait("MOUNT")
        app.send("designer")
        two = app.inspect(lambda s: sections(s) == ["Markets", "Expression Designer"], "designer")
        assert two["layout"]["dirty"] and two["subscriptions"] == 2
        for row, frame in zip(two["layout"]["windows"], frames(two), strict=True):
            screen = next(s for s in screens if s["name"] == row["display"])
            assert screen["usable"] and frame["scale"] == screen["scale"]
            work = screen["work"]
            for axis, size in (("x", "width"), ("y", "height")):
                assert (
                    work[axis] <= frame[axis]
                    and frame[axis] + frame[size] <= work[axis] + work[size]
                )
        app.send("close")
        app.wait("PROMPT")
        app.send("save")
        app.wait("EXIT")
    assert cli("status")["backend_pid"] == started["backend_pid"]
    assert cli("stop")["state"] == "stopped"
    with desktop() as app:
        reopened = app.inspect(lambda s: s["subscriptions"] == 2)
        assert frames(reopened) == frames(two)
        assert sections(reopened) == ["Markets", "Expression Designer"]
        assert not reopened["layout"]["dirty"]
        app.send("remount")
        app.inspect(lambda s: len(app.mounts) >= 3 and s["subscriptions"] == 2)
        assert all(m["state"] == "stopped" for m in app.mounts)
        app.send("pending")
        app.wait("PENDING")
        app.send("close")
        app.wait("DRAINING")
        app.wait("EXIT")
    with desktop() as app:
        resumed = app.inspect(lambda s: s["subscriptions"] == 2)
        assert frames(resumed) == frames(two)
        assert sections(resumed) == ["Markets", "Results"]
        app.send("secondary-close")
        app.wait("CLOSED")
        closed = app.inspect(lambda s: len(s["frames"]) == 1 and s["subscriptions"] == 1)
        assert closed["layout"]["dirty"]
        app.send("displays")
        app.send("restore")
        app.inspect(lambda s: s["subscriptions"] == 2)
        assert sections(app.inspect()) == ["Markets", "Expression Designer"]
        app.send("dismiss")
        app.send("move")
        moved = app.inspect()
        destination = next(
            s for s in screens if s["name"] == two["layout"]["windows"][1]["display"]
        )
        assert frames(moved)[0]["scale"] == destination["scale"]
        assert moved["layout"]["windows"][0]["display"] == destination["name"]
        app.send("add")
        app.inspect(lambda s: s["subscriptions"] == 3)
        app.send("close")
        app.wait("PROMPT")
        # Force the last-good-copy replacement to fail in this disposable profile.
        backup = live.parent / "webview/Profile/previous.json"
        backup.unlink(missing_ok=True)
        backup.mkdir()
        try:
            app.send("save")
            app.wait("CLOSE_FAILED")
            failed = app.inspect()
            assert failed["layout"]["dirty"] and failed["subscriptions"] == 3
        finally:
            backup.rmdir()
        app.send("cancel-overview")
        app.inspect(lambda s: s["subscriptions"] == 3 and sections(s)[0] == "Overview")
        app.send("close")
        app.wait("PROMPT")
        app.send("discard")
        app.wait("EXIT")
    with desktop() as app:
        restored = app.inspect(lambda s: s["subscriptions"] == 2)
        assert frames(restored) == frames(two)
        assert sections(restored) == ["Overview", "Expression Designer"]
        app.send("displays")
        app.send("save-layout")
        app.wait("SAVED")
        app.close()
    assert cli("status")["state"] == "stopped"
    missing_assignments(live)
    missing_primary(live, screens)
    assert cli("status")["state"] == "stopped"


def missing_primary(live, screens):
    # Simulate a missing primary binding without changing the Windows topology.
    destination = next((s for s in screens if s["primary"] and s["usable"]), None)
    if destination is None:
        destination = next(s for s in reversed(screens) if s["usable"])
    path = live.parent / "webview/Profile/profile.json"
    doc = json.loads(path.read_text("utf8"))
    doc["session"]["windows"] = {}
    main, designer = doc["layout"]["windows"]
    main["section"] = "Markets"
    main["placement"].update(monitor="absent-left", maximized=True)
    main["placement"]["reference"]["device"] = "absent-left"
    designer["section"] = "Expression Designer"
    designer["placement"].update(monitor=destination["name"], maximized=True)
    designer["placement"]["reference"]["device"] = None
    path.write_text(json.dumps(doc), "utf8")
    with desktop() as app:
        for _ in range(2):
            status = app.inspect(lambda s: s["subscriptions"] == 2)
            assert sections(status) == ["Markets", "Expression Designer"]
            rows = status["layout"]["windows"]
            assert [row["missing"] for row in rows] == [True, False]
            assert all(row["display"] == destination["name"] for row in rows)
            assert not status["layout"]["dirty"]
            first, second = frames(status)
            work = destination["work"]
            scale = destination["scale"]
            if work["width"] >= 2 * round(760 * scale) and work["height"] >= round(560 * scale):
                assert work["x"] <= first["x"] < first["x"] + first["width"] <= second["x"]
                assert second["x"] + second["width"] <= work["x"] + work["width"]
        app.send("displays")
        app.send("save-layout")
        app.wait("SAVED")
        app.close()
    saved = json.loads(path.read_text("utf8"))
    assert saved["layout"]["windows"] == doc["layout"]["windows"]


def missing_assignments(live):
    # Simulate unplugged hardware by changing only these synthetic assignments.
    path = live.parent / "webview/Profile/profile.json"
    original = json.loads(path.read_text("utf8"))
    missing = json.loads(path.read_text("utf8"))
    for i, row in enumerate(missing["layout"]["windows"]):
        row["placement"]["monitor"] = f"absent-{i}"
        row["placement"]["reference"]["device"] = f"absent-{i}"
    path.write_text(json.dumps(missing), "utf8")
    with desktop() as app:
        start = app.inspect()
        assert len(start["frames"]) == 1 and start["frames"][0]["id"] == "main"
        assert all(w["missing"] for w in start["layout"]["windows"])
        app.send("recover")
        recovered = app.inspect(lambda s: s["subscriptions"] == 2)
        assert not recovered["layout"]["dirty"]
        app.send("displays")
        app.send("save-layout")
        app.wait("SAVED")
        app.close()
    saved = json.loads(path.read_text("utf8"))
    assert saved["layout"]["windows"] == missing["layout"]["windows"]
    saved["layout"]["windows"] = original["layout"]["windows"]
    path.write_text(json.dumps(saved), "utf8")
    with desktop() as app:
        restored = app.inspect(lambda s: s["subscriptions"] == 2)
        assert len(restored["frames"]) == 2
        assert not any(w["missing"] for w in restored["layout"]["windows"])
        app.close()
