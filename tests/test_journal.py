"""Storage guarantees for simultaneous supervisor and backend transitions."""

import sqlite3
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import replace

import pytest

from backend.adapters.journal import RETENTION_MS, Journal, Position, Writer
from backend.domain.history import Transition

NOW = 1_800_000_000_000
LOSS = Transition("1" * 32, NOW, "a" * 32, "worker_lost", "arbitrary.batch")


@pytest.fixture
def journal(tmp_path, monkeypatch):
    monkeypatch.setenv("PYPYTHIA_RUNTIME", str(tmp_path))
    (tmp_path / "State").mkdir()
    return Journal()


def snapshot(journal):
    with closing(sqlite3.connect(journal.path)) as db:
        return (
            db.execute("SELECT generation,high,floor FROM history").fetchone(),
            db.execute("SELECT sequence,event_id FROM events ORDER BY sequence").fetchall(),
        )


def test_concurrent_writers_and_replay(journal):
    other = replace(LOSS, event_id="2" * 32)
    assert journal.persist((), NOW)

    def write(index):
        writer = Journal()
        batch = (LOSS, other) if index % 2 else (other, LOSS)
        for _ in range(5):
            if writer.persist(batch, NOW):
                return True
        return False

    with ThreadPoolExecutor(2) as pool:
        assert all(pool.map(write, range(10)))
    (generation, high, floor), rows = snapshot(journal)
    assert len(generation) == 32 and high == 2 and floor == 0
    assert [n for n, _ in rows] == [1, 2] and {key for _, key in rows} == {
        LOSS.event_id,
        other.event_id,
    }
    assert not journal.persist((replace(LOSS, worker_type="changed"),), NOW)
    assert snapshot(journal) == ((generation, high, floor), rows) and journal.warning.exists()


def test_idle_retention_and_reopened_sequence(journal):
    first = replace(LOSS, occurred_at_unix_ms=NOW - RETENTION_MS)
    second = replace(first, event_id="2" * 32, occurred_at_unix_ms=first.occurred_at_unix_ms + 1)
    assert journal.persist((first, second), NOW, expire=True)
    (generation, high, floor), rows = snapshot(journal)
    assert high == 2 and floor == 0 and len(rows) == 2
    assert journal.persist((), NOW + 1, expire=True)
    assert snapshot(journal) == ((generation, 2, 1), [(2, second.event_id)])
    assert journal.persist((), NOW + 2, expire=True)
    assert snapshot(journal) == ((generation, 2, 2), [])
    third = replace(LOSS, event_id="3" * 32)
    assert Journal().persist((first, third), NOW + 2)
    assert snapshot(journal) == ((generation, 3, 2), [(3, third.event_id)])
    with closing(sqlite3.connect(journal.path)) as db:
        assert Position.resume(db, generation, 0) == Position(generation, 2, "expired", 2)
        assert Position.resume(db, generation, 2) == Position(generation, 2, expired_through=2)
        with pytest.raises(ValueError):
            Position.resume(db, generation, 4)


def test_contention_raises_independent_warning_and_resumes(journal):
    assert journal.persist((), NOW)
    with closing(sqlite3.connect(journal.path)) as busy:
        busy.execute("BEGIN IMMEDIATE")
        start = time.monotonic()
        assert not journal.persist((LOSS,), NOW)
        assert time.monotonic() - start < 1
        assert journal.warning.exists()
    assert journal.persist((LOSS,), NOW)
    assert snapshot(journal)[1] == [(1, LOSS.event_id)] and journal.warning.exists()


def test_timer_expires_history_without_new_events(journal):
    past = replace(LOSS, occurred_at_unix_ms=NOW - RETENTION_MS)
    assert journal.persist((past,), NOW)
    now = [NOW]
    with closing(Writer(journal, clock=lambda: now[0], interval=0.02)):
        now[0] += 1
        deadline = time.monotonic() + 3
        while snapshot(journal)[1] and time.monotonic() < deadline:
            time.sleep(0.01)
        assert not snapshot(journal)[1]


def test_stalled_storage_never_blocks_submission_or_stop(journal, monkeypatch):
    entered, release = threading.Event(), threading.Event()
    persist = journal.persist

    def stall(*args, **kwargs):
        entered.set()
        release.wait(5)
        return persist(*args, **kwargs)

    monkeypatch.setattr(journal, "persist", stall)
    writer = Writer(journal, clock=lambda: NOW)
    try:
        assert entered.wait(2)
        start = time.monotonic()
        for _ in range(300):
            writer.publish(LOSS)
        assert writer.incomplete.is_set()
        writer.close()
        assert time.monotonic() - start < 1
    finally:
        release.set()
        writer.thread.join(3)
    assert not writer.thread.is_alive() and journal.warning.exists()
    assert snapshot(journal)[1] == [(1, LOSS.event_id)]


def test_damaged_database_is_retained(journal):
    damaged = b"invalid SQLite header" * 64
    journal.path.write_bytes(damaged)
    assert not journal.persist((LOSS,), NOW)
    assert journal.warning.exists() and journal.path.read_bytes() == damaged


@pytest.mark.parametrize(
    "fields",
    [
        {"worker_type": "../private/path"},
        {"worker_type": "bad argument"},
        {"worker_type": "x" * 129},
        {"kind": "stack trace"},
        {"kind": "provider_ready"},
        {"launch": "secret"},
        {"event_id": "raw text"},
        {"occurred_at_unix_ms": True},
    ],
)
def test_reject_unsafe_details(fields):
    with pytest.raises(ValueError):
        replace(LOSS, **fields)


def records(journal):
    with closing(sqlite3.connect(journal.path)) as db:
        return db.execute(
            "SELECT event_id,occurred_at_unix_ms,launch,kind FROM events ORDER BY sequence"
        ).fetchall()


def test_supervisor_process_dies_after_status_before_publish(journal):
    import subprocess
    import sys

    from backend.adapters.lifecycle import control, state

    (journal.path.parent.parent / "Logs").mkdir()
    program = """
import os
from backend.adapters.lifecycle import Recorder, take_lock
from backend.adapters.journal import Writer, Journal

with take_lock("supervisor"):
    writer = Writer(Journal())
    writer.publish = lambda item: os._exit(67)
    Recorder(writer, {}).record("failed", "a"*32, reason="token=secret input and private path")
"""
    assert subprocess.run([sys.executable, "-B", "-c", program], timeout=15).returncode == 67
    confirmed = state()["transition"]
    assert set(confirmed) == {"event_id", "occurred_at_unix_ms", "launch", "kind"}
    assert confirmed["kind"] == "backend_failed"
    assert journal.persist((), int(time.time() * 1000)) and not records(journal)
    generation = snapshot(journal)[0][0]
    control("reset")
    assert snapshot(journal)[0] == (generation, 2, 0)
    failed, stopped = records(journal)
    assert failed == tuple(
        confirmed[k] for k in ("event_id", "occurred_at_unix_ms", "launch", "kind")
    )
    assert stopped[2:] == ("", "backend_stopped")
    assert b"secret" not in journal.path.read_bytes()


def test_replay_carries_confirmation_across_start_and_ignores_unknown_status(journal):
    from backend.adapters.lifecycle import Recorder, state

    (journal.path.parent.parent / "Logs").mkdir()
    with closing(Writer(journal)) as writer:
        first = Recorder(writer, {})
        first.record("running", "1" * 32)
        previous = state()["transition"]
        first.record("running", "1" * 32)
        first.record("starting", "2" * 32)
        assert state()["transition"] == previous
    with closing(Writer(journal)) as writer:
        Recorder(writer, state()).record("running", "2" * 32)
        Recorder(writer, {"transition": {**previous, "kind": "provider_ready"}})
    assert journal.warning.exists()
    assert [row[2:] for row in records(journal)] == [
        ("1" * 32, "backend_started"),
        ("2" * 32, "backend_started"),
    ]


def test_explicit_replacement_guards_and_rebases(journal):
    from backend.adapters.lifecycle import control, state, take_lock, write

    assert journal.persist((LOSS,), NOW)
    old = snapshot(journal)[0][0]
    with pytest.raises(SystemExit, match="stopped state"):
        control("replace-journal")
    write("state.json", {"state": "stopped", "launch": "", "transition": {}})
    with take_lock("supervisor"), pytest.raises(SystemExit, match="Supervisor active"):
        control("replace-journal")
    with take_lock("backend"), pytest.raises(SystemExit, match="Backend active"):
        control("replace-journal")
    with pytest.raises(SystemExit, match="healthy"):
        control("replace-journal")
    with closing(sqlite3.connect(journal.path)) as db:
        db.execute("BEGIN EXCLUSIVE")
        with pytest.raises(SystemExit, match="refused"):
            control("replace-journal")
    assert snapshot(journal)[0] == (old, 1, 0)
    bad = b"corrupt" * 128
    journal.path.write_bytes(bad)
    control("replace-journal")
    assert journal.warning.exists() and "transition" not in state()
    assert [p.read_bytes() for p in journal.path.parent.glob("*.damaged")] == [bad]
    (generation, high, floor), _ = snapshot(journal)
    assert generation != old and (high, floor) == (1, 0)
    assert records(journal)[0][2:] == ("", "history_gap")
    with closing(sqlite3.connect(journal.path)) as db:
        assert Position.resume(db, old, 999) == Position(generation, 0, "replaced")
    assert journal.persist((LOSS,), NOW)
    assert snapshot(journal)[0] == (generation, 2, 0)


def test_two_real_process_writers(journal):
    import subprocess
    import sys

    program = """
import sys,time
from backend.adapters.journal import Journal,observed,utc_ms
batch = tuple(observed('worker_lost', 'b'*32, sys.argv[1]) for _ in range(25))
for _ in range(10):
    if Journal().persist(batch,utc_ms()):
        break
else:
    sys.exit(1)
"""
    args = [sys.executable, "-B", "-c", program]
    with subprocess.Popen([*args, "cpu"]) as left, subprocess.Popen([*args, "custom"]) as right:
        assert left.wait(15) == right.wait(15) == 0
    rows = snapshot(journal)[1]
    assert [r[0] for r in rows] == list(range(1, 51)) and len({r[1] for r in rows}) == 50


def test_interior_expiry_alerts_without_skipping_survivors(journal):
    batch = tuple(
        replace(LOSS, event_id=f"{i:032x}", occurred_at_unix_ms=NOW + offset)
        for i, offset in enumerate((1, 0, 2))
    )
    assert journal.persist(batch, NOW + 2)
    for _ in range(2):
        assert journal.persist((), NOW + 1 + RETENTION_MS, expire=True)
    (generation, high, floor), rows = snapshot(journal)
    assert (high, floor) == (3, 0) and [index for index, _ in rows] == [1, 3]
    with closing(sqlite3.connect(journal.path)) as db:
        assert Position.resume(db, generation, 0) == Position(generation, 0, "expired", 2)
        assert Position.resume(db, generation, 1) == Position(generation, 1, "expired", 2)
        assert Position.resume(db, generation, 2) == Position(generation, 2, expired_through=2)


def test_interrupted_repair_retains_earlier_uncommitted_failure(journal):
    import subprocess
    import sys

    from backend.adapters.lifecycle import Recorder, state

    (journal.path.parent.parent / "Logs").mkdir()
    assert journal.persist((), int(time.time() * 1000))
    program = """
import os,sys,threading
from backend.adapters.lifecycle import Recorder,control,state,take_lock
from backend.adapters.journal import Writer,Journal
Writer._run = lambda self: threading.Event().wait(15)
enqueue = Writer.publish
def interrupt(self,item):
    if item.kind == sys.argv[1]:
        os._exit(71)
    return enqueue(self,item)
Writer.publish = interrupt
if sys.argv[1] == 'backend_failed':
    with take_lock('supervisor'):
        Recorder(Writer(Journal()),state()).record("failed","a"*32)
else:
    control("reset")
"""
    confirmations = []
    for kind in ["backend_failed", "backend_stopped"]:
        assert (
            subprocess.run([sys.executable, "-B", "-c", program, kind], timeout=10).returncode == 71
        )
        item = state()["transition"]
        assert item["kind"] == kind
        confirmations.append(item["event_id"])
    assert not records(journal)
    with closing(Writer(journal)) as writer:
        recorder = Recorder(writer, state())
        for _, ack in recorder.pending:
            assert ack.wait(3)
        recorder.record("starting", "c" * 32)
        assert "pending_transitions" not in state()
    assert [row[0] for row in records(journal)] == confirmations
    assert not journal.warning.exists()


def test_supervisor_backlog_is_bounded_and_declares_overflow(journal, monkeypatch):
    from backend.adapters.lifecycle import Recorder, state

    (journal.path.parent.parent / "Logs").mkdir()
    with closing(Writer(journal)) as writer:
        monkeypatch.setattr(writer, "publish", lambda _: threading.Event())
        recorder = Recorder(writer, {})
        for i in range(Recorder.MAX_PENDING + 2):
            recorder.record("recovering", f"{i:032x}")
        assert state()["history_incomplete"] is True
        assert len(state()["pending_transitions"]) == Recorder.MAX_PENDING
    assert journal.warning.exists()


def test_shutdown_bounded_even_when_warning_and_database_stall(journal, monkeypatch):
    stalled, release, warning = threading.Event(), threading.Event(), threading.Event()

    def stuck(*args, **kwargs):
        stalled.set()
        release.wait(5)
        return False

    def warn():
        warning.set()
        release.wait(5)

    monkeypatch.setattr(journal, "persist", stuck)
    monkeypatch.setattr(journal, "mark_incomplete", warn)
    writer = Writer(journal)
    try:
        assert stalled.wait(3)
        start = time.monotonic()
        writer.close()
        assert time.monotonic() - start < 1 and writer.incomplete.is_set()
        assert warning.wait(1)
    finally:
        release.set()
        writer.thread.join(3)


def test_interruption_at_replacement_never_replays_archived_state(journal, monkeypatch):
    from pathlib import Path

    from backend.adapters.lifecycle import Recorder, control, state

    (journal.path.parent.parent / "Logs").mkdir()
    with closing(Writer(journal)) as writer:
        recorder = Recorder(writer, {})
        recorder.record("failed", "e" * 32)
        recorder.record("stopped", "")
    journal.path.write_bytes(b"damaged" * 100)
    swap = Path.replace

    def interrupt(path, target):
        result = swap(path, target)
        if target == journal.path:
            raise InterruptedError("interrupted after replacement")
        return result

    with monkeypatch.context() as patch:
        patch.setattr(Path, "replace", interrupt)
        with pytest.raises(SystemExit, match="after replacement"):
            control("replace-journal")
    with closing(Writer(journal)) as writer:
        Recorder(writer, state()).record("running", "f" * 32)
    assert [row[3] for row in records(journal)] == ["history_gap", "backend_started"]
    assert journal.warning.exists()
