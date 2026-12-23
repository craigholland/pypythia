"""A desktop profile and a runtime have independent lifetimes."""

import os
from pathlib import Path

import pytest
from test_live import cli, webview
from test_live import live as live


@pytest.mark.skipif(os.getenv("PYPYTHIA_LIVE") != "1", reason="requires isolated Windows runtime")
def test_runtime_reset_and_desktop_profile_are_independent(live):
    from backend.adapters.runtime import write

    # The debug WebView must use only the disposable browser data directory.
    folder = Path(os.environ["WEBVIEW2_USER_DATA_FOLDER"]) / "Profile"
    assert folder.parent == live.parent / "webview"
    folder.mkdir(parents=True)
    profile = folder / "profile.json"
    future = b'{"version":2}'
    profile.write_bytes(future)
    launch = cli("start")
    assert webview()["backend_pid"] == launch["backend_pid"]
    assert (folder / "profile.lock").is_file()
    assert cli("stop")["state"] == "stopped"

    write("state.json", dict(state="running", supervisor=os.getpid(), launch="old"))
    assert cli("reset")["state"] == "stopped"
    assert webview()["state"] == "stopped"
    assert profile.read_bytes() == future
    stopped = live / "State/state.json"
    before = stopped.read_bytes()
    profile.unlink()
    assert webview()["state"] == "stopped"
    assert stopped.read_bytes() == before
    assert not profile.exists()
