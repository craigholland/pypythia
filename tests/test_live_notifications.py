"""Real desktop event catch-up, confirmations, acknowledgements and reconciliation."""

import json
import os
import subprocess
import time
from unittest.mock import Mock

import psutil
import pytest
from test_live import BIN, cli, wait_until
from test_live import live as live
from test_live_windows import desktop

from backend.adapters.runtime import read, write


def document(path, *, seconds=2):
    # Windows can briefly deny a read during replacement. Only retry the file access.
    deadline = time.monotonic() + seconds
    while True:
        try:
            data = path.read_bytes()
            break
        except (FileNotFoundError, PermissionError) as error:
            if time.monotonic() >= deadline:
                raise TimeoutError(f"Timed out reading {path.name}") from error
            time.sleep(0.03)
    return json.loads(data)


def event_ids(snapshot):
    return [event["event_id"] for event in snapshot["events"]]


def caught_up(mirror, page):
    snapshot = document(mirror)
    # The new launch's events and their cursor must arrive in the same replacement.
    if snapshot["next"] != page["next"] and event_ids(snapshot) != event_ids(page):
        return False
    assert snapshot["next"] == page["next"]
    assert event_ids(snapshot) == event_ids(page)
    return True


def test_interrupted_document_read():
    path = Mock()
    path.name = "notifications.json"
    page = {"events": [], "next": {"generation": "g", "sequence": "7"}}
    path.read_bytes.side_effect = [
        FileNotFoundError(),
        PermissionError(),
        json.dumps(page).encode(),
    ]
    assert caught_up(path, page)
    path.read_bytes.side_effect = PermissionError()
    with pytest.raises(TimeoutError, match="notifications.json") as timeout:
        document(path, seconds=0)
    assert isinstance(timeout.value.__cause__, PermissionError)


def test_invalid_snapshot_is_not_retried():
    path = Mock()
    page = {"events": [], "next": {"generation": "g", "sequence": "7"}}
    path.read_bytes.side_effect = [
        b"",
        b'{"events":[]}',
        b'{"events":[],"next":{"generation":"g","sequence":"6"}}',
    ]
    with pytest.raises(json.JSONDecodeError):
        caught_up(path, page)
    with pytest.raises(KeyError, match="next"):
        caught_up(path, page)
    with pytest.raises(AssertionError):
        caught_up(path, page)


@pytest.mark.skipif(os.getenv("PYPYTHIA_LIVE") != "1", reason="isolated Windows only")
def test_replay_and_offline_bell(live):
    folder = live.parent / "webview/Profile"
    mirror = folder / "notifications.json"
    profile = folder / "profile.json"

    def ids():
        return event_ids(document(mirror))

    def acknowledge(app, key):
        def saved():
            app.send("mark")
            return profile.is_file() and key in document(profile)["read_ids"]

        app.send("bell")
        wait_until(saved)

    running = cli("start")
    with desktop() as app:
        wait_until(lambda: mirror.is_file() and ids())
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
    expected = event_ids(journal)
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
                and caught_up(mirror, page)
                else None
            )

        page = wait_until(reconciled)
        received = ids()
        assert received == event_ids(page)
        assert received.count(stopped) == received.count(failed) == 1
        assert page["next"]["generation"] == journal["next"]["generation"]
        read_ids = document(profile)["read_ids"]
        assert stopped in read_ids and failed not in read_ids
        app.close()
    assert cli("stop")["state"] == "stopped"
