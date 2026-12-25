"""Two readers on the real host while an unrelated worker and mirror are unavailable."""

import os
from dataclasses import asdict, replace
from threading import Event
from unittest.mock import Mock
from uuid import uuid4

import grpc
import pytest
from test_live import cleanup, cli, wait_until
from test_live_backup import media as media
from test_live_storage import DB, manage
from test_live_workers import configure
from test_market_publication import CALENDAR, PLAN, at, sources

from backend.adapters import exposure, maintenance, market_store, runtime
from backend.adapters.rpc import channel, metadata, serve
from backend.api.market_access import Markets
from backend.domain.errors import CancelledRead, MarketLimit
from backend.domain.market_access import Development, ReadPolicy
from backend.domain.market_replay import MarketView
from backend.domain.market_time import AVAILABILITY_RULE
from backend.exposure import maintain
from backend.market_publication import publish
from backend.research_engine.market_access import MarketAccess
from backend.research_engine.market_reader import MarketReader
from pythia_api.v1 import market_pb2 as pb
from pythia_api.v1 import market_pb2_grpc as api
from pythia_api.v1 import platform_pb2 as host
from pythia_api.v1 import platform_pb2_grpc as service

pytestmark = pytest.mark.skipif(os.getenv("PYPYTHIA_LIVE") != "1", reason="disposable Windows host")
LEFT = at("2024-01-31 23:59:58")
TIE = LEFT + 1_000_000
RIGHT = TIE + 3_000_000


def bars(version, name, seq=4):
    return pb.ReadBarsRequest(
        page=pb.MarketPageRequest(request_id=name, limit=1),
        query=pb.BarQuery(
            key=pb.DatasetKey(version=version, instrument=PLAN.instrument),
            timeframes=[1, 2, 3, 4, 5, 6],
            policy_revision=PLAN.revision,
            range=pb.MarketRange(start_utc_us=LEFT, end_utc_us=RIGHT),
            cursor=pb.MarketCursor(available_utc_us=RIGHT, source_sequence=seq),
        ),
    )


def cancel_blocked_reads(reader, platform, version, headers):
    def waiting(db, table):
        return db.execute(
            "SELECT count(*) FROM pg_locks WHERE relation=%s::regclass "
            "AND database=(SELECT oid FROM pg_database WHERE datname=current_database()) "
            "AND NOT granted",
            (table,),
        ).fetchone()[0]

    with maintenance.administrator() as db, db.transaction():
        db.execute("LOCK TABLE market_versions IN ACCESS EXCLUSIVE MODE")
        work = [
            reader.ReadBars.future(bars(version, f"blocked{i}"), metadata=headers, timeout=5)
            for i in range(3)
        ]
        wait_until(lambda: waiting(db, "market_versions") == 3, seconds=2)
        for _ in range(4):
            assert platform.GetHealth(host.Empty(), metadata=headers, timeout=1).database_ready
        assert all(w.cancel() for w in work)
        wait_until(lambda: waiting(db, "market_versions") == 0, seconds=1)
    for table in ("schema_history", "market_versions"):
        with maintenance.administrator() as db, db.transaction():
            if table == "schema_history":
                db.execute("LOCK TABLE schema_history IN ACCESS EXCLUSIVE MODE")
            else:
                db.execute("LOCK TABLE market_versions IN ACCESS EXCLUSIVE MODE")
            deadline = reader.ReadBars.future(
                bars(version, "expires-" + table), metadata=headers, timeout=0.6
            )
            wait_until(lambda table=table: waiting(db, table) == 1, seconds=0.5)
            with pytest.raises(grpc.RpcError) as error:
                deadline.result(timeout=2)
            assert error.value.code() == grpc.StatusCode.DEADLINE_EXCEEDED
            wait_until(lambda table=table: waiting(db, table) == 0, seconds=0.6)
    assert not exposure.snapshot().events


def test_catalog_rechecks_current_bytes_and_identity_on_hits(tmp_path, monkeypatch):
    home = tmp_path / "Runtime"
    monkeypatch.setenv("PYPYTHIA_RUNTIME", str(home))
    call = market_store.CatalogRead(lambda: None)
    try:
        manage("init")
        policy = asdict(ReadPolicy(PLAN.revision, *PLAN.periods))
        runtime.write("settings.json", runtime.read("settings.json") | {"market_policy": policy})
        version = publish(PLAN, CALENDAR, sources(tmp_path))
        store = market_store.MarketStore(tmp_path / "Datasets", CALENDAR.identity)

        def resolve():
            return store.resolve(version, PLAN.instrument, call)

        scope = resolve()
        assert scope and resolve() is scope
        connection = call.db
        assert connection and connection.autocommit
        # Alter only this isolated synthetic catalog, keeping the cache key unchanged.
        with maintenance.administrator() as db:
            db.execute("ALTER ROLE pythia_app NOLOGIN")
            with pytest.raises(ValueError, match="role unavailable"):
                resolve()
            db.execute("ALTER ROLE pythia_app LOGIN")
            digest = db.execute("SELECT digest FROM schema_history WHERE version=1").fetchone()[0]
            db.execute("UPDATE schema_history SET digest='invalid' WHERE version=1")
            with pytest.raises(ValueError, match="schema history"):
                resolve()
            db.execute("UPDATE schema_history SET digest=%s WHERE version=1", (digest,))
            raw = db.execute("SELECT manifest FROM market_versions").fetchone()[0]
            db.execute("UPDATE market_versions SET manifest=%s", (raw + b" ",))
            with pytest.raises(ValueError, match="catalog identity"):
                resolve()
            db.execute("UPDATE market_versions SET manifest=convert_to(repeat('x',8388609),'UTF8')")
            with pytest.raises(MarketLimit):
                resolve()
            db.execute("UPDATE market_versions SET manifest=%s, revision='changed'", (raw,))
            with pytest.raises(ValueError, match="catalog identity"):
                resolve()
            db.execute("UPDATE market_versions SET revision=%s", (PLAN.revision,))
            assert resolve() == scope
            db.execute("DELETE FROM market_versions")
            assert resolve() is None
        assert call.db is connection
    finally:
        call.close()
        cleanup(home, DB)
    assert connection.closed


def test_busy_worker_two_versions_and_disconnected_mirror(tmp_path, media, monkeypatch):
    home = tmp_path / "source" / "Runtime"
    try:
        diagnostic = manage("init")
        maintain(media)
        media.rename(tmp_path / "offline")
        _, _, proof = configure(home, tmp_path, monkeypatch)
        cfg = runtime.read("settings.json")
        policy = asdict(ReadPolicy(PLAN.revision, *PLAN.periods))
        runtime.write("settings.json", cfg | {"market_policy": policy})
        items = sources(tmp_path)
        a = publish(PLAN, CALENDAR, items)
        b = publish(replace(PLAN, price_scale=5), CALENDAR, items)
        status = cli("start")
        assert "market_snapshot_v1" in status["features"]
        headers = metadata() + (("x-pythia-launch", status["launch"]),)
        with channel(cfg["port"]) as conn:
            reader = api.MarketDataStub(conn)
            platform = service.PlatformStub(conn)

            def call(op, q):
                return op(q, metadata=headers, timeout=4)

            def denied(op, q, code):
                with pytest.raises(grpc.RpcError) as failure:
                    call(op, q)
                assert failure.value.code() == code
                if code == grpc.StatusCode.PERMISSION_DENIED:
                    assert failure.value.details() == "Market read refused"

            listing = pb.ListDatasetsRequest(page=pb.MarketPageRequest(request_id="list", limit=1))
            with pytest.raises(grpc.RpcError) as unauth:
                reader.ListDatasets(listing, timeout=2)
            assert unauth.value.code() == grpc.StatusCode.UNAUTHENTICATED
            first = call(reader.ListDatasets, listing)
            assert first.entries[0].key.version == min(a, b) and first.page.next
            assert call(reader.ReadBars, bars(a, "warm")).series
            cancel_blocked_reads(reader, platform, a, headers)
            req = host.Submission(submission_id=str(uuid4()), dataset=diagnostic, executor="quartz")
            pause = proof.with_suffix(".pause")
            trace = proof.with_suffix(".dispatch")
            pause.touch()
            try:
                work = platform.SubmitDiagnostic.future(req, metadata=headers, timeout=12)
                wait_until(trace.exists, seconds=4)
                left, right = bars(a, "one"), bars(b, "two")
                page = call(reader.ReadBars, left)
                other = call(reader.ReadBars, right)
                assert page.price_scale == 4 and other.price_scale == 5 and page.page.next
                assert page.series[0].bars[0].quote_count == 5
                assert page.series[0].bars[0].bid.open * 10 == other.series[0].bars[0].bid.open
                assert page.series[-1].bars[0].status == pb.MarketBar.FINAL
                assert page == call(reader.ReadBars, left)
                assert call(platform.GetHealth, host.Empty()).backend_pid == status["backend_pid"]
                assert not work.done() and trace.read_text().split() == [req.submission_id]
            finally:
                pause.unlink()
            receipt = work.result(timeout=4)
            c = publish(replace(PLAN, price_scale=6), CALENDAR, items)
            listing.page.continuation = first.page.next
            second = call(reader.ListDatasets, listing)
            assert second.page.snapshot_id == first.page.snapshot_id and not second.page.next
            assert second.entries[0].key.version == max(a, b)
            listing.page.CopyFrom(pb.MarketPageRequest(request_id="new", limit=3))
            assert {v.key.version for v in call(reader.ListDatasets, listing).entries} == {a, b, c}
            assert call(reader.ReadBars, left) == page and call(reader.ReadBars, right) == other
            left.page.continuation = page.page.next
            tail = call(reader.ReadBars, left)
            assert tail.page.snapshot_id == page.page.snapshot_id and not tail.page.next
            assert len(tail.series) == 6 and not tail.series[0].bars
            assert tail.series[-1].bars[0].status == pb.MarketBar.DEVELOPING
            left.query.key.version = b
            denied(reader.ReadBars, left, grpc.StatusCode.FAILED_PRECONDITION)
            denied(reader.ReadBars, bars("missing", "unknown"), grpc.StatusCode.NOT_FOUND)
            early = bars(a, "early")
            early.query.cursor.CopyFrom(pb.MarketCursor(available_utc_us=TIE, source_sequence=0))
            assert call(reader.ReadBars, early).series[0].bars[0].quote_count == 2
            early.query.advance_one_quote = True
            early.page.request_id = "step"
            step = call(reader.ReadBars, early)
            assert step.cursor.source_sequence == 1 and step.series[0].bars[0].quote_count == 3
            assert call(reader.ReadBars, early) == step
            end = bars(a, "done")
            end.query.advance_one_quote = True
            denied(reader.ReadBars, end, grpc.StatusCode.NOT_FOUND)
            inspect = pb.InspectQualityRequest(
                page=pb.MarketPageRequest(request_id="inspect", limit=2),
                key=right.query.key,
                policy_revision=PLAN.revision,
                range=right.query.range,
            )
            months = call(reader.InspectQuality, inspect).months
            assert [m.rows for m in months] == [3, 2]
            assert months[0].identical_duplicates == months[0].timestamp_reversals == 1
            assert months[1].differing_price_groups == 1 and not months[1].volume_available
            assert not exposure.snapshot().events
            blocked = bars(a, "cross-week")
            blocked.query.range.start_utc_us = at("2024-02-05 00:00:00")
            blocked.query.range.end_utc_us = blocked.query.range.start_utc_us + 1
            blocked.query.cursor.available_utc_us = blocked.query.range.start_utc_us
            for _ in range(2):
                denied(reader.ReadBars, blocked, grpc.StatusCode.PERMISSION_DENIED)
            assert len(exposure.snapshot().events) == 1
            assert (
                call(platform.GetReceipt, req) == receipt
                and call(platform.SubmitDiagnostic, req) == receipt
            )
            assert trace.read_text().split() == [req.submission_id]
            runtime.write(
                "settings.json", cfg | {"market_policy": policy | {"revision": "new-split"}}
            )
            denied(reader.ReadBars, right, grpc.StatusCode.FAILED_PRECONDITION)
    finally:
        cleanup(home, DB)


def test_rpc_cancel_releases_only_its_slot(media, tmp_path):
    launch = "b" * 32
    policy = ReadPolicy(PLAN.revision, *PLAN.periods)
    dev = Development(
        "fixture",
        PLAN.instrument,
        policy.revision,
        policy.development,
        CALENDAR.identity,
        AVAILABILITY_RULE,
        "development",
        "development",
    )
    gate = MarketAccess(
        "desktop",
        launch,
        CALENDAR,
        lambda: policy,
        lambda *_: dev,
        Mock(),
        lambda: 1,
        lambda _: None,
    )
    release = Event()
    started = [Event() for _ in range(3)]
    cancelled = Event()

    def block(permit, check):
        name = permit.selection.request_id
        if name.startswith("seek"):
            started[int(name[-1])].set()
            try:
                for _ in range(1000):
                    if release.wait(0.01):
                        break
                    check()
            except CancelledRead:
                cancelled.set()
                raise
        return MarketView(4, (), lambda *_: (), lambda *_: ())

    reader = MarketReader(gate, Mock(), block)
    try:
        manage("init")
        port = runtime.read("settings.json")["port"]
        server = serve(Markets(reader), api.add_MarketDataServicer_to_server, port)
        try:
            with channel(port) as conn:
                read = api.MarketDataStub(conn).ReadBars
                auth = metadata() + (("x-pythia-launch", launch),)
                work = [
                    read.future(bars("fixture", f"seek{i}"), metadata=auth, timeout=6)
                    for i in range(3)
                ]
                assert all(flag.wait(3) for flag in started)
                with pytest.raises(grpc.RpcError) as busy:
                    read(bars("fixture", "extra"), metadata=auth, timeout=1)
                assert busy.value.code() == grpc.StatusCode.RESOURCE_EXHAUSTED
                assert work[0].cancel() and cancelled.wait(2)
                assert not reader._cache
                assert not any(w.done() for w in work[1:])
                replacement = read(bars("fixture", "replacement"), metadata=auth, timeout=1)
                assert all(s.coverage == pb.BarSeries.EMPTY for s in replacement.series)
                release.set()
                assert all(w.result(timeout=2).series == replacement.series for w in work[1:])
        finally:
            release.set()
            server.stop(1).wait()
    finally:
        cleanup(tmp_path / "source" / "Runtime", DB)
