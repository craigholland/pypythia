"""Read-only event snapshots, cursor reconciliation and fail-closed storage faults."""

import sqlite3
from contextlib import closing
from dataclasses import replace

import pytest
from test_journal import LOSS, NOW, snapshot
from test_journal import journal as journal

from backend.adapters.history import Reader
from backend.adapters.journal import RETENTION_MS
from backend.api.platform import _page
from backend.domain.errors import CursorAhead, HistoryUnavailable
from backend.domain.history import Cursor, FeedStatus, Transition
from pythia_api.v1 import platform_pb2 as pb


@pytest.fixture
def reader(journal):
    return Reader(journal, lambda: False)


def test_missing_database_is_never_created_by_reads(reader, journal):
    with pytest.raises(HistoryUnavailable):
        reader.read(1, None)
    assert not journal.path.exists() and not journal.warning.exists()
    assert reader.status() == FeedStatus(False, True)
    assert journal.persist((), NOW)
    empty = reader.read(1, None)
    assert empty.next.sequence == 0 and not empty.has_more and not empty.events
    assert reader.status() == FeedStatus(True, False)
    assert Reader(journal, lambda: True).read(1, None).gap == "incomplete"
    journal.mark_incomplete()
    assert reader.status() == FeedStatus(True, True)
    assert reader.read(1, None).gap == "incomplete"


def test_snapshot_during_append_and_lost_reply(reader, journal):
    batch = tuple(replace(LOSS, event_id=f"{i:032x}") for i in range(258))
    assert journal.persist(batch[:257], NOW)
    # Another connection holds an uncommitted append while we drain equal-time observations.
    with closing(sqlite3.connect(journal.path)) as writer:
        writer.execute("BEGIN IMMEDIATE")
        journal._append(writer, batch[-1])
        first = reader.read(256, None)
        assert first.has_more and first.next.sequence == 256
        lost = reader.read(1, first.next)
        assert not lost.has_more and lost.next.sequence == 257
        writer.commit()
    before = snapshot(journal)
    retry = reader.read(1, first.next)
    assert retry.events == lost.events and retry.next == lost.next and retry.has_more
    last = reader.read(1, retry.next)
    assert last.next.sequence == 258 and not last.has_more
    assert first.events + retry.events + last.events == tuple(enumerate(batch, start=1))
    assert reader.read(1, last.next).next == last.next and snapshot(journal) == before


def test_expiry_rebases_and_reports_holes_without_skipping_survivors(reader, journal):
    batch = tuple(
        replace(LOSS, event_id=f"{i:032x}", occurred_at_unix_ms=NOW + n)
        for i, n in enumerate((0, 1, 0, 2))
    )
    assert journal.persist(batch, NOW + 2)
    start = Cursor(snapshot(journal)[0][0], 0)
    assert journal.persist((), NOW + RETENTION_MS + 1, expire=True)
    first = reader.read(1, start)
    assert first.gap == "expired" and first.events == ((2, batch[1]),) and first.has_more
    assert reader.read(1, None) == first
    second = reader.read(1, first.next)
    assert second.gap == "expired" and second.events == ((4, batch[3]),)
    assert not second.has_more and not reader.read(1, second.next).gap
    assert journal.persist((), NOW + RETENTION_MS + 3, expire=True)
    empty = reader.read(1, start)
    assert empty.gap == "expired" and empty.next == second.next and not empty.events
    assert reader.read(1, None).gap == ""


def test_large_positions_and_replacement_before_range_check(reader, journal):
    assert journal.persist((), NOW)
    large = 2**53
    with closing(sqlite3.connect(journal.path)) as db, db:
        db.execute("UPDATE history SET high=?,floor=?,expired_through=?", (large,) * 3)
    assert journal.persist((LOSS,), NOW)
    first = reader.read(1, None)
    wire = _page(first)
    assert wire.next.sequence == wire.events[0].sequence == large + 1
    with pytest.raises(CursorAhead):
        reader.read(1, Cursor(first.next.generation, 2**64 - 1))
    assert reader.status().available
    journal.mark_incomplete()
    new = reader.read(1, Cursor("0" * 32, 2**64 - 1))
    assert new.gap == "replaced" and new.next == first.next and reader.status().history_incomplete


@pytest.mark.parametrize("kind", Transition.CODES)
def test_all_transition_codes_have_a_wire_mapping(reader, journal, kind):
    worker = LOSS.worker_type if Transition.CODES[kind][0] == "worker" else ""
    assert journal.persist((replace(LOSS, kind=kind, worker_type=worker),), NOW)
    (event,) = _page(reader.read(1, None)).events
    assert event.kind == pb.RuntimeEvent.Kind.Value("KIND_" + kind.upper())
    assert event.worker_type == worker and not event.reason_code


@pytest.mark.parametrize(
    "assignment",
    ["component='bad'", "worker_type='unsafe/path'", "event_id='bad'", "kind='unknown'"],
)
def test_invalid_persisted_context_never_reaches_a_client(reader, journal, assignment):
    assert journal.persist((LOSS,), NOW)
    with closing(sqlite3.connect(journal.path)) as db, db:
        db.execute("UPDATE events SET " + assignment)
    with pytest.raises(HistoryUnavailable, match="^History unavailable$"):
        reader.read(1, None)
    assert reader.status() == FeedStatus(False, True)
    assert not journal.warning.exists()


@pytest.mark.parametrize(
    "damage",
    [
        "UPDATE history SET high=2",
        "UPDATE history SET high=4",
        "DELETE FROM events WHERE sequence=3",
        "DELETE FROM events WHERE sequence=2",
        "DELETE FROM events WHERE sequence=1",
        "UPDATE history SET expired_through=2",
    ],
)
def test_damaged_bounds_or_missing_rows_withhold_the_cursor(reader, journal, damage):
    batch = tuple(replace(LOSS, event_id=f"{i:032x}") for i in range(3))
    assert journal.persist(batch, NOW)
    with closing(sqlite3.connect(journal.path)) as db, db:
        db.execute(damage)
    for limit in (1, 2, 256):
        with pytest.raises(HistoryUnavailable):
            reader.read(limit, None)
        assert reader.status() == FeedStatus(False, True)


def test_legitimately_expired_tail_does_not_invent_progress(reader, journal):
    newer = replace(LOSS, event_id="2" * 32, occurred_at_unix_ms=NOW + 1)
    assert journal.persist((newer, LOSS), NOW + 1)
    assert journal.persist((), NOW + 1 + RETENTION_MS, expire=True)
    page = reader.read(1, None)
    assert page.gap == "expired" and page.events == ((1, newer),) and not page.has_more
    empty = reader.read(1, page.next)
    assert empty.next == page.next and empty.gap == "expired" and not empty.events
    third = replace(newer, event_id="3" * 32)
    assert journal.persist((third,), NOW + 1 + RETENTION_MS)
    assert reader.read(1, page.next).events == ((3, third),)
