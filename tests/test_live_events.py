"""Authenticated event replay and independent runtime status on an isolated Windows root."""

import os
import sqlite3
import subprocess as sp
import sys
from contextlib import closing

import grpc
import pytest
from test_live import BIN, cli, wait_until
from test_live import live as live

from backend.adapters.native import take_lock
from backend.adapters.rpc import authenticate, channel, metadata, serve
from backend.adapters.runtime import read, write
from pythia_api.v1 import platform_pb2 as pb
from pythia_api.v1 import platform_pb2_grpc as api

pytestmark = pytest.mark.skipif(
    os.getenv("PYPYTHIA_LIVE") != "1", reason="requires isolated Windows runtime"
)


def rejected(*args):
    result = sp.run([BIN, "events", *args], capture_output=True, timeout=10)
    assert result.returncode and not result.stdout
    return result.stderr


def resume(cursor):
    return cli("events", "256", cursor["generation"], cursor["sequence"])


def test_launch_bound_reads(live):
    running = cli("start")
    launch = (("x-pythia-launch", running["launch"]),)
    auth = metadata()
    bound = auth + launch
    first = wait_until(lambda: (page := cli("events"))["events"] and page)
    assert first["gap"] == 0
    after = pb.RuntimeCursor(generation=first["next"]["generation"], sequence=2**64 - 1)
    with channel(read("settings.json")["port"]) as connection:
        service = api.PlatformStub(connection)
        valid = pb.RuntimeEventRequest(limit=1)
        invalid = pb.RuntimeEventRequest(limit=257)
        for headers, request, code in (
            (launch, invalid, grpc.StatusCode.UNAUTHENTICATED),
            (auth + bound, valid, grpc.StatusCode.UNAUTHENTICATED),
            ((("authorization", "invalid"),) + launch, valid, grpc.StatusCode.UNAUTHENTICATED),
            (auth, valid, grpc.StatusCode.FAILED_PRECONDITION),
            (bound + launch, valid, grpc.StatusCode.FAILED_PRECONDITION),
            (auth + (("x-pythia-launch", "old"),), invalid, grpc.StatusCode.FAILED_PRECONDITION),
            (bound, invalid, grpc.StatusCode.INVALID_ARGUMENT),
            (
                bound,
                pb.RuntimeEventRequest(limit=1, after=pb.RuntimeCursor()),
                grpc.StatusCode.INVALID_ARGUMENT,
            ),
            (bound, pb.RuntimeEventRequest(limit=1, after=after), grpc.StatusCode.OUT_OF_RANGE),
        ):
            with pytest.raises(grpc.RpcError) as error:
                service.GetRuntimeEvents(request, metadata=headers, timeout=3)
            assert error.value.code() == code
    assert b"ahead" in rejected("1", after.generation, str(after.sequence))
    for args in [
        ("0",),
        ("257",),
        ("1", "g", "1"),
        ("1", after.generation, "01"),
        ("1", after.generation),
    ]:
        assert b"Expected" in rejected(*args)
    assert cli("status")["backend_pid"] == running["backend_pid"]
    assert not list((live / "Requests").glob("*.json"))


def test_replay_after_stop_and_reset(live):
    cli("start")
    cursor = wait_until(lambda: (page := cli("events"))["events"] and page["next"])
    stopped = cli("stop")
    assert stopped["state"] == "stopped"
    before = {p.name: p.read_bytes() for p in (live / "State").iterdir() if p.is_file()}
    assert b"not running" in rejected()
    assert cli("status") == stopped
    assert before == {p.name: p.read_bytes() for p in (live / "State").iterdir() if p.is_file()}
    settings = read("settings.json")
    try:
        write("settings.json", settings | {"workers": 0})
        assert sp.run([BIN, "start"], capture_output=True, timeout=30).returncode
    finally:
        write("settings.json", settings)
    failed = cli("status")
    assert failed["state"] == "failed" and b"not running" in rejected()
    assert cli("reset")["state"] == "stopped"
    current = cli("start")

    def caught_up():
        page = resume(cursor)
        return (
            page
            if any(e["launch"] == current["launch"] and e["kind"] == 1 for e in page["events"])
            else None
        )

    page = wait_until(caught_up)
    assert page["next"]["generation"] == cursor["generation"] and page["gap"] == 0
    assert resume(cursor) == page
    for status, kind in ((stopped, 3), (failed, 4)):
        expected = status["transition"]
        (event,) = (e for e in page["events"] if e["event_id"] == expected["event_id"])
        assert event["kind"] == kind and event["launch"] == expected["launch"]
        assert event["occurred_at_unix_ms"] == expected["occurred_at_unix_ms"]
    empty = resume(page["next"])
    assert not empty["events"] and not empty["has_more"] and empty["next"] == page["next"]


def test_read_outage_and_forced_replacement(live):
    running = cli("start")
    path = live / "State/events.sqlite3"
    old = cli("events")["next"]
    with closing(sqlite3.connect(path)) as busy:
        busy.execute("BEGIN EXCLUSIVE")
        assert b"incomplete" in rejected()
        status = cli("status")
        assert status["backend_pid"] == running["backend_pid"]
        assert status["event_feed"] == {"available": False, "history_incomplete": True}
        assert status["history_incomplete"]
    assert resume(old)["next"]["generation"] == old["generation"]
    assert cli("status")["event_feed"]["available"]
    cli("stop")
    damage = b"bad journal" * 256
    path.write_bytes(damage)
    assert cli("start")["state"] == "running"
    assert b"incomplete" in rejected()
    assert cli("status")["history_incomplete"]
    assert cli("stop")["history_incomplete"] and path.read_bytes() == damage
    sp.run([sys.executable, "-m", "backend.lifecycle", "replace-journal"], check=True, timeout=10)
    cli("start")
    page = resume(old)
    assert page["gap"] == 2 and page["history_incomplete"]
    assert page["events"][0]["kind"] == 11 and page["next"]["generation"] != old["generation"]
    assert resume(page["next"])["gap"] == 3
    cli("stop")


def test_unconfirmed_and_unsupported_states(live):
    cli("start")
    cli("stop")
    previous = read("state.json")
    launch = "a" * 32
    status = pb.Health(contract_major=1, launch=launch)
    calls = []

    class Legacy(api.PlatformServicer):
        def GetHealth(self, request, context):
            authenticate(context)
            return status

        def GetRuntimeEvents(self, request, context):
            calls.append(request.limit)
            if len(calls) == 1:
                context.abort(grpc.StatusCode.UNIMPLEMENTED, "old server")
            write("state.json", dict(state="running", launch="b" * 32))
            return pb.RuntimeEventPage(next=pb.RuntimeCursor(generation="c" * 32))

    warning = live / "State/history-incomplete"
    saved = warning.with_suffix(".saved")
    if warning.exists():
        warning.replace(saved)
    try:
        write(
            "state.json", previous | dict(state="running", launch=launch, history_incomplete=True)
        )

        def assert_unconfirmed(state):
            snapshot = cli("status")
            assert snapshot["state"] == state and "transition" not in snapshot
            assert snapshot["history_incomplete"] and not warning.exists()
            assert rejected()

        assert_unconfirmed("stale")
        with take_lock("supervisor"):
            assert_unconfirmed("recovering")
            with take_lock("backend"):
                assert_unconfirmed("unavailable")
                server = serve(
                    Legacy(), api.add_PlatformServicer_to_server, read("settings.json")["port"]
                )
                try:
                    status.launch = "c" * 32
                    assert_unconfirmed("conflict")
                    status.launch = launch
                    assert b"does not support" in rejected() and not calls
                    status.event_feed.available = True
                    assert b"does not support" in rejected()
                    assert b"launch changed" in rejected()
                    assert calls == [64, 64]
                finally:
                    server.stop(0).wait()
    finally:
        if saved.exists():
            saved.replace(warning)
        write("state.json", previous)
