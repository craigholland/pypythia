"""One synthetic monthly ZIP through the actual CLI, IPC and hidden chart canvases."""

import os
import subprocess
from dataclasses import asdict, replace
from uuid import uuid4

import grpc
import pytest
from test_live import BIN, cleanup, cli
from test_live_backup import media as media
from test_live_storage import DB, manage
from test_live_windows import desktop, sections
from test_market_publication import CALENDAR, PLAN, at, monthly

from backend.adapters import runtime
from backend.adapters.rpc import channel, metadata
from backend.domain.exposure import Period
from backend.domain.market_access import ReadPolicy
from backend.exposure import maintain
from backend.market_publication import publish
from pythia_api.v1 import market_pb2 as pb
from pythia_api.v1 import market_pb2_grpc as api

pytestmark = pytest.mark.skipif(os.getenv("PYPYTHIA_LIVE") != "1", reason="isolated Windows only")
LEFT = at("2024-02-01")
RIGHT = at("2024-02-01 01:00:00")
MAX = str(2**64 - 1)


def denied(version, status, plan):
    headers = metadata() + (("x-pythia-launch", status["launch"]),)
    with channel(runtime.read("settings.json")["port"]) as conn:
        read = api.MarketDataStub(conn).ReadBars
        for period in plan.periods[1:3]:
            start = period.start_us
            req = pb.ReadBarsRequest(
                page=pb.MarketPageRequest(request_id=str(uuid4()), limit=1),
                query=pb.BarQuery(
                    key=pb.DatasetKey(version=version, instrument=plan.instrument),
                    range=pb.MarketRange(start_utc_us=start, end_utc_us=start + 1),
                    policy_revision=plan.revision,
                    cursor=pb.MarketCursor(available_utc_us=start, source_sequence=0),
                    timeframes=[pb.MINUTE_5],
                ),
            )
            with pytest.raises(grpc.RpcError) as failure:
                read(req, metadata=headers, timeout=5)
            assert failure.value.code() == grpc.StatusCode.PERMISSION_DENIED
            assert failure.value.details() == "Market read refused"
            args = [
                BIN,
                "market",
                "bars",
                plan.instrument,
                version,
                plan.revision,
                str(start),
                str(start + 1),
                str(start),
                "0",
                "5m",
            ]
            result = subprocess.run(args, timeout=15, capture_output=True, text=True)
            assert result.returncode and result.stdout == ""
            assert result.stderr.strip() == "Market read refused."


def windows():
    with desktop() as app:

        def probe(name):
            app.send(name)
            return app.wait("MOUNT")["state"]

        first = {"version": "0", "charts": 1, "logos": 0, "zoomed": False}
        second = {"version": "1", "charts": 6, "logos": 0, "zoomed": True}
        assert probe("chart-one") == first
        app.send("add")
        app.wait("MOUNT")
        app.inspect(lambda s: s["subscriptions"] == 2)
        app.send("displays")
        app.send("save-layout")
        app.wait("SAVED")
        assert probe("chart-other") == second
        assert probe("chart-six") == first | {"charts": 6}
        assert probe("chart-deny") == "denied"
        assert probe("chart-refuse") == "clear"
        app.send("designer")
        app.inspect(lambda s: sections(s) == ["Markets", "Expression Designer"])
        assert probe("chart-check") == second
        info = app.inspect(lambda s: sections(s) == ["Markets", "Markets"])
        assert not info["layout"]["dirty"]
        app.close()


def test_monthly_clients_with_disconnected_mirror(tmp_path, media, monkeypatch):
    home = tmp_path / "source"
    monkeypatch.delenv("PYPYTHIA_RUNTIME")
    monkeypatch.setenv("PYPYTHIA_HOME", str(home))
    monkeypatch.setenv("WEBVIEW2_USER_DATA_FOLDER", str(home / "webview"))
    monkeypatch.setenv("ENABLE_PYTHIA_CORE", "false")
    cuts = [at("2024-01-01"), *[at(f"2024-02-05 00:{m}:00") for m in ("05", "10", "15", "20")]]
    plan = replace(PLAN, periods=tuple(Period(a, b) for a, b in zip(cuts, cuts[1:], strict=False)))
    try:
        manage("init")
        maintain(media)
        media.rename(tmp_path / "offline")
        policy = ReadPolicy(plan.revision, *plan.periods)
        runtime.write(
            "settings.json", runtime.read("settings.json") | {"market_policy": asdict(policy)}
        )
        item = monthly(
            tmp_path, "202402", "".join(f"20240201 00{m:02}00,1.1000,1.1002,0\n" for m in range(60))
        )
        versions = sorted(publish(replace(plan, price_scale=n), CALENDAR, [item]) for n in [4, 5])
        status = cli("start")
        catalog = cli("market", "catalog")[0]
        assert [e["key"]["version"] for e in catalog["entries"]] == versions
        for version in versions:
            select = [plan.instrument, version, plan.revision, str(LEFT), str(RIGHT)]
            assert cli("market", "quality", *select)[0]["months"][0]["rows"] == "60"
            one = cli("market", "bars", *select, str(RIGHT - 1), MAX, "5m")[0]
            six = cli("market", "bars", *select, str(RIGHT - 1), MAX)[0]
            assert len(six["series"]) == 6 and one["series"] == six["series"][-1:]
            assert len(one["series"][0]["bars"]) == 12 and six["cursor"]["sourceSequence"] == MAX
        denied(versions[0], status, plan)
        windows()
        assert cli("status")["backend_pid"] == status["backend_pid"]
    finally:
        cleanup(home / "Runtime", DB)
