"""Production ZIP to authenticated wire replay against an independent tick reference."""

import json
import os
from dataclasses import asdict
from datetime import datetime, timedelta
from uuid import uuid4

import grpc
import psutil
import pytest
from replay_reference import DAY, MINUTE, SECOND, WIDTHS, expected, position, span, utc
from test_live import cleanup, cli, wait_until
from test_live_backup import media as media
from test_live_storage import DB, manage
from test_live_workers import configure
from test_market_publication import CALENDAR, monthly

from backend.adapters import exposure, runtime
from backend.adapters.rpc import channel, metadata
from backend.domain.exposure import Period
from backend.domain.market_access import ReadPolicy
from backend.domain.market_bars import CompletedBars, Publication
from backend.exposure import maintain
from backend.market_publication import publish
from pythia_api.v1 import market_pb2 as pb
from pythia_api.v1 import market_pb2_grpc as api
from pythia_api.v1 import platform_pb2 as host
from pythia_api.v1 import platform_pb2_grpc as service

pytestmark = pytest.mark.skipif(os.getenv("PYPYTHIA_LIVE") != "1", reason="disposable Windows host")
CUTS = [utc(s) for s in ("2024-01-01", "2024-11-12", "2024-11-13", "2024-11-14", "2024-12-01")]
PLAN = Publication(
    "EURUSD",
    "synthetic-replay",
    tuple(Period(a, b) for a, b in zip(CUTS, CUTS[1:], strict=False)),
    0,
)
WEEK = utc("2024-01-28 22:00")
FEB = utc("2024-02-01 05:00")  # Midnight in the fixed source clock.
TIE = FEB - SECOND
PREFIX = [(TIE, 100, 105), (TIE - SECOND, 97, 99)]
EXTREME = (TIE, 900000, 900003)
DUPLICATE = PREFIX[0]
NEXT = (FEB, 101, 112)
BOUNDS = (FEB - 2 * SECOND, FEB + 4 * 60 * MINUTE)


def version(tmp_path, ticks):
    folder = tmp_path / uuid4().hex
    folder.mkdir()
    files = {}
    for at, bid, ask in ticks:
        wall = datetime(1970, 1, 1) + timedelta(microseconds=at, hours=-5)
        month = wall.strftime("%Y%m")
        files.setdefault(month, []).append(f"{wall:%Y%m%d %H%M%S},{bid},{ask},0\n")
    assert list(files) == sorted(files)
    return publish(
        PLAN, CALENDAR, [monthly(folder, m, "".join(lines)) for m, lines in files.items()]
    )


def query(key, cursor, *, bounds=BOUNDS, advance=False):
    return pb.ReadBarsRequest(
        page=pb.MarketPageRequest(request_id=str(uuid4()), limit=128),
        query=pb.BarQuery(
            key=pb.DatasetKey(version=key, instrument=PLAN.instrument),
            timeframes=list(WIDTHS),
            policy_revision=PLAN.revision,
            range=span(*bounds),
            cursor=position(*cursor),
            advance_one_quote=advance,
        ),
    )


def compare(response, request, ticks, weeks=(WEEK,), **options):
    assert response.page.snapshot_id
    reference = expected(request, ticks, weeks, **options)
    reference.page.snapshot_id = response.page.snapshot_id
    assert response == reference
    return response.series


@pytest.fixture
def backend(tmp_path, media, monkeypatch):
    home = tmp_path / "source" / "Runtime"
    try:
        diagnostic = manage("init")
        maintain(media)
        media.rename(tmp_path / "offline")
        _, _, proof = configure(home, tmp_path, monkeypatch)
        cfg = runtime.read("settings.json")
        runtime.write(
            "settings.json",
            cfg | {"market_policy": asdict(ReadPolicy(PLAN.revision, *PLAN.periods))},
        )
        status = cli("start")
        headers = metadata() + (("x-pythia-launch", status["launch"]),)
        with channel(cfg["port"]) as conn:
            yield (
                api.MarketDataStub(conn).ReadBars,
                headers,
                service.PlatformStub(conn),
                diagnostic,
                proof,
                status,
            )
    finally:
        cleanup(home, DB)


def test_observable_prefix_same_second_and_delayed_delivery(backend, tmp_path, monkeypatch):
    read, headers, *_ = backend

    def checked(key, ticks, cursor, *, advance=False, delays=None):
        request = query(key, cursor, advance=advance)
        return compare(read(request, metadata=headers, timeout=5), request, ticks, delays=delays)

    later = (FEB + 180 * MINUTE, 125, 126)
    variants = [
        PREFIX + [NEXT],
        PREFIX + [EXTREME, NEXT, later],
        PREFIX + [DUPLICATE, EXTREME, NEXT, (FEB + MINUTE, 105, 110)],
        PREFIX + [(TIE, 2, 1000000), NEXT, (FEB + 190 * MINUTE, 102, 105)],
    ]
    keys = [version(tmp_path, rows) for rows in variants]
    assert len(set(keys)) == len(keys)
    earlier = [checked(k, rows, (TIE, 0)) for k, rows in zip(keys, variants, strict=True)]
    assert all(value == earlier[0] for value in earlier)
    assert all(s.bars[0].quote_count == 2 for s in earlier[0])
    for i in (1, 2):
        stepped = checked(keys[i], variants[i], (TIE, 0), advance=True)
        assert all(s.bars[0].quote_count == 3 for s in stepped)
        if i == 2:
            assert all(
                s.bars[0].bid == prev.bars[0].bid
                for s, prev in zip(stepped, earlier[0], strict=True)
            )
            stepped = checked(keys[i], variants[i], (TIE, 2), advance=True)
        assert all(s.bars[0].bid.high == EXTREME[1] for s in stepped)

    # A known hole can grow up to the cursor, never to the next future observation.
    copies = [
        PREFIX + [NEXT] + suffix for suffix in ([], [later], [(FEB + 150 * MINUTE, 5, 1000000)])
    ]
    elapsed = [checked(version(tmp_path, rows), rows, (FEB + 30 * MINUTE, 0)) for rows in copies]
    assert elapsed[0] == elapsed[1] == elapsed[2]
    assert all(s.gaps[0].range.end_utc_us == FEB + 30 * MINUTE for s in elapsed[0])

    # Inject a delayed final at publication. The catalog hashes and serves the actual files.
    ready = (FEB + MINUTE, 7)
    original = CompletedBars.finish

    def delayed(self, *args):
        for period, row in original(self, *args):
            if row["timeframe"] == "5m" and row["end_us"] == FEB:
                row.update(available_us=ready[0], available_sequence=ready[1])
            yield period, row

    monkeypatch.setattr(CompletedBars, "finish", delayed)
    held = version(tmp_path, variants[0])
    delays = {(pb.MINUTE_5, FEB - 5 * MINUTE): ready}
    # Close is inclusive for delivery. The quote on that boundary is still two
    # sequence positions away and belongs only to the following interval.
    assert checked(keys[0], variants[0], (FEB, 0))[-1].bars[0].status == pb.MarketBar.FINAL
    (before_next,) = checked(held, variants[0], (FEB, 0), delays=delays)[-1].bars
    assert before_next.status == pb.MarketBar.DEVELOPING
    for cursor in ((FEB, 2), (FEB + MINUTE, 6), ready):
        first, second = checked(held, variants[0], cursor, delays=delays)[-1].bars
        assert first.status == (pb.MarketBar.FINAL if cursor == ready else pb.MarketBar.DEVELOPING)
        assert first.interval.end_utc_us == second.interval.start_utc_us == FEB


def test_weekends_and_both_offset_changes(backend, tmp_path):
    read, headers, *_ = backend
    for before, after in [
        ("2024-03-03 22:00", "2024-03-10 21:00"),
        ("2024-10-27 21:00", "2024-11-03 22:00"),
    ]:
        weeks = (utc(before), utc(after))
        close, opening = weeks[0] + 5 * DAY, weeks[1]
        ticks = [
            (weeks[0], 99, 105),
            (close - SECOND, 101, 103),
            (close, 5000, 6000),
            (opening - SECOND, 5, 5000),
            (opening, 103, 104),
            (opening + 5 * MINUTE, 100, 102),
        ]
        key = version(tmp_path, ticks)
        for cursor in (
            (close - SECOND, 1),
            (close, 2),
            (opening - SECOND, 3),
            (opening, 4),
            (opening + 5 * MINUTE, 5),
        ):
            request = query(key, cursor, bounds=(close - SECOND, opening + 5 * MINUTE))
            compare(read(request, metadata=headers, timeout=5), request, ticks, weeks)
    # This narrow development request's weekly candle would enter protected time.
    opening = utc("2024-11-10 22:00")
    key = version(tmp_path, [(opening, 100, 105), (CUTS[2], 500, 600)])
    restricted = query(key, (opening, 0), bounds=(opening, opening + SECOND))
    with pytest.raises(grpc.RpcError) as failure:
        read(restricted, metadata=headers, timeout=5)
    assert failure.value.code() == grpc.StatusCode.PERMISSION_DENIED
    assert len(exposure.snapshot().events) == 1


def test_simultaneous_reads_survive_publication_worker_loss_and_eviction(backend, tmp_path):
    read, headers, platform, diagnostic, proof, status = backend
    histories = [PREFIX + [NEXT], PREFIX + [EXTREME, NEXT]]
    keys = [version(tmp_path, rows) for rows in histories]
    requests = [query(k, (FEB, 4)) for k in keys]
    pause = proof.with_suffix(".pause")
    trace = proof.with_suffix(".dispatch")
    job = host.Submission(submission_id=str(uuid4()), dataset=diagnostic, executor="quartz")
    pause.touch()
    try:
        work = platform.SubmitDiagnostic.future(job, metadata=headers, timeout=20)
        wait_until(trace.exists, seconds=5)
        futures = [read.future(req, metadata=headers, timeout=5) for req in requests]
        pages = [task.result(timeout=6) for task in futures]
        for page, request, rows in zip(pages, requests, histories, strict=True):
            compare(page, request, rows)
        assert pages[0].series != pages[1].series
        assert not work.done()
    finally:
        pause.unlink()
    receipt = work.result(timeout=5)
    third = version(tmp_path, PREFIX + [DUPLICATE, NEXT])
    assert third not in keys
    pid = json.loads(proof.read_text())["pid"]
    child = psutil.Process(pid)
    assert receipt.worker_pid == pid and str(proof) in child.cmdline()
    assert status["backend_pid"] in [p.pid for p in child.parents()]
    child.kill()
    child.wait(5)

    def replaced():
        try:
            new = json.loads(proof.read_text())["pid"]
            health = platform.GetHealth(host.Empty(), metadata=headers, timeout=2)
            return (
                new != pid and health.provider_ready and health.backend_pid == status["backend_pid"]
            )
        except OSError, json.JSONDecodeError:
            return False

    wait_until(replaced)
    # Distinct cursors force both original entries out of the 32-result cache.
    for n in range(33):
        seek = query(third, (FEB + n * SECOND, 4))
        assert read(seek, metadata=headers, timeout=5).cursor == seek.query.cursor
    for page, request, rows in zip(pages, requests, histories, strict=True):
        assert read(request, metadata=headers, timeout=5) == page
        fresh = query(request.query.key.version, (FEB, 4))
        assert compare(read(fresh, metadata=headers, timeout=5), fresh, rows) == page.series
    assert trace.read_text().split() == [job.submission_id]
    assert not exposure.snapshot().events
