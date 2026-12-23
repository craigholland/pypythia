"""Real desktop event catch-up, confirmations, acknowledgements and reconciliation."""

import json
import os
import subprocess

import psutil
import pytest
from test_live import BIN, cli, wait_until
from test_live import live as live
from test_live_windows import desktop

from backend.adapters.runtime import read, write

pytestmark = pytest.mark.skipif(os.getenv("PYPYTHIA_LIVE") != "1", reason="isolated Windows only")


def test_replay_and_offline_bell(live):
    folder = live.parent / "webview/Profile"
    mirror = folder / "notifications.json"
    profile = folder / "profile.json"

    def document(path):
        try:
            return json.loads(path.read_bytes())
        except FileNotFoundError, PermissionError:
            return {}

    def ids():
        return [event["event_id"] for event in document(mirror).get("events", [])]

    def acknowledge(app, key):
        def saved():
            app.send("mark")
            return key in document(profile).get("read_ids", [])

        app.send("bell")
        wait_until(saved)

    running = cli("start")
    with desktop() as app:
        wait_until(ids)
        app.close()
    # Lose a real worker while the entire desktop is closed.
    worker = psutil.Process(running["cpu_pids"][0])
    assert worker in psutil.Process(running["backend_pid"]).children(recursive=True)
    worker.kill()
    worker.wait(5)

    def recovered():
        events = cli("events")["events"]
        return [e["kind"] for e in events if e["worker_type"] == "cpu"][-2:] == [5, 6]

    wait_until(recovered)
    journal = cli("events")
    expected = [e["event_id"] for e in journal["events"]]
    with desktop() as app:
        app.send("add")
        app.wait("MOUNT")
        app.inspect(lambda state: state["subscriptions"] == 2)
        wait_until(lambda: ids() == expected)
        app.send("remount")
        app.wait("MOUNT")
        app.inspect(lambda state: state["subscriptions"] == 2)
        assert document(mirror)["next"] == journal["next"]
        stopped = cli("stop")["transition"]["event_id"]
        wait_until(lambda: ids() == [*expected, stopped])
        assert document(mirror)["next"] == journal["next"]
        acknowledge(app, stopped)
        assert cli("status")["state"] == "stopped"
        app.send("close")
        app.wait("PROMPT")
        app.send("discard")
        app.wait("EXIT")

    with desktop() as app:
        app.send("bell")
        app.inspect()
        assert cli("status")["state"] == "stopped"
        assert ids().count(stopped) == 1
        settings = read("settings.json")
        try:
            write("settings.json", settings | {"workers": 0})
            assert subprocess.run([BIN, "start"], capture_output=True, timeout=30).returncode
        finally:
            write("settings.json", settings)
        failed = cli("status")["transition"]["event_id"]
        wait_until(lambda: failed in ids())
        assert document(mirror)["next"] == journal["next"]
        assert failed not in document(profile)["read_ids"]
        assert cli("reset")["state"] == "stopped"
        current = cli("start")

        def reconciled():
            page = cli("events")
            return (
                page
                if any(e["kind"] == 1 and e["launch"] == current["launch"] for e in page["events"])
                and document(mirror)["next"] == page["next"]
                else None
            )

        page = wait_until(reconciled)
        assert ids() == [e["event_id"] for e in page["events"]]
        assert ids().count(stopped) == ids().count(failed) == 1
        assert page["next"]["generation"] == journal["next"]["generation"]
        assert (
            stopped in document(profile)["read_ids"] and failed not in document(profile)["read_ids"]
        )
        app.close()
    assert cli("stop")["state"] == "stopped"
