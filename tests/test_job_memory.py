import pytest


@pytest.mark.parametrize(
    ("settings", "gib"),
    [
        ({}, 4),
        ({"job_memory_limit_gib": 1}, 1),
        ({"job_memory_limit_gib": 6}, 6),
        ({"job_memory_limit_gib": 1024}, 1024),
    ],
)
def test_job_memory_limit_bytes(tmp_path, monkeypatch, settings, gib):
    monkeypatch.setenv("PYPYTHIA_HOME", str(tmp_path))
    from backend.adapters.runtime import job_memory_limit_bytes

    assert job_memory_limit_bytes(settings) == gib * 1024**3


@pytest.mark.parametrize("value", [True, False, "4", None, 4.0, 1.5, -1, 0, 1025, [], {}])
def test_invalid_limit_rejected_before_containment(tmp_path, monkeypatch, value):
    monkeypatch.setenv("PYPYTHIA_HOME", str(tmp_path))
    monkeypatch.setenv("PYPYTHIA_LAUNCH", "test")
    from backend import server

    files = {
        "state.json": {"state": "starting", "launch": "test"},
        "settings.json": {"job_memory_limit_gib": value},
    }
    monkeypatch.setattr(server, "take_lock", lambda name: True)
    monkeypatch.setattr(server, "read", files.__getitem__)
    monkeypatch.setattr(server, "contain", lambda *args: pytest.fail("Unexpected Job Object"))
    with pytest.raises(ValueError, match="job_memory_limit_gib.*integer.*1.*1024"):
        server.main()
