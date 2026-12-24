"""Exercise the offline chart trial without any downloaded package or visible window."""

import pytest

from backend.domain.market_time import Timeframe
from tools.chart_trial.fixture import fixture
from tools.chart_trial.run import PACKAGES, bundle


def test_synchronized_history_and_replay():
    data = fixture()
    assert data == fixture()
    assert list(data["history"]) == list(Timeframe)
    for clock, slots in data["history"].items():
        assert len(slots) == 96
        assert len({slot["time"] for slot in slots}) == 96
        gaps = [slot for slot in slots if slot["status"] == "GAP"]
        assert len(gaps) == int(clock == Timeframe.FIVE_MINUTES)
        assert all(set(slot) == {"time", "status"} for slot in gaps)
    frames = data["frames"]
    assert len(frames) == 110
    assert frames[0]["cursor"]["availableUtcUs"] == frames[1]["cursor"]["availableUtcUs"]
    for i, frame in enumerate(frames):
        assert frame["cursor"]["sourceSequence"] == str(2**53 + i)
        assert list(frame["updates"]) == list(Timeframe)
        for clock, changes in frame["updates"].items():
            assert changes[-1]["status"] == "DEVELOPING"
            if i == 100 and clock == Timeframe.FIVE_MINUTES:
                assert changes[0] == frames[99]["updates"][clock][-1] | {"status": "FINAL"}
                assert changes[1]["time"] == changes[0]["time"] + 300
            else:
                assert len(changes) == 1


def test_tied_quotes_and_independent_spread_extrema():
    frames = fixture()["frames"]
    for clock in Timeframe:
        first, second, third = (f["updates"][clock][0] for f in frames[:3])
        assert first["bid"][3] != second["bid"][3]
        assert first["spread"] == ["1"] * 4
        assert third["spread"] == ["1", "5", "1", "5"]
        assert int(third["ask"][1]) - int(third["bid"][1]) != 5


@pytest.mark.parametrize("name", PACKAGES)
def test_invalid_artifact_rejected_before_unpacking(tmp_path, name):
    (tmp_path / PACKAGES[name][0]).write_bytes(b"different")
    with pytest.raises(ValueError, match="digest"):
        bundle(tmp_path, name)
