"""Use the actual supervisor loop and Windows locks with a virtual clock."""

import os
import subprocess as sp
from pathlib import Path
from types import SimpleNamespace

import pytest


@pytest.fixture
def supervisor(monkeypatch, tmp_path):
    monkeypatch.setenv("PYPYTHIA_HOME", str(tmp_path))
    from backend.adapters import lifecycle as lc

    for folder in ("State", "Logs"):
        (tmp_path / "Runtime" / folder).mkdir(parents=True)

    now = 0.0
    launches = []

    def advance(seconds):
        nonlocal now
        now += seconds

    def simulate(*attempts):
        plans = iter(attempts)

        class Process:
            def __init__(self, args, *, env, **_):
                duration, ready, intent = next(plans)
                launch = env["PYPYTHIA_LAUNCH"]
                launches.append(launch)
                self.end = now + duration
                if ready:
                    lc.write("ready.json", {"launch": launch})
                if intent:
                    lc.write("intent.json", {"launch": launch, "action": intent})

            def poll(self):
                return 1 if now >= self.end else None

            def wait(self):
                return self.poll()

        monkeypatch.setattr(
            lc, "sp", SimpleNamespace(Popen=Process, CREATE_NO_WINDOW=0, DEVNULL=-1)
        )
        lc.supervise(True)
        return lc.state()

    monkeypatch.setattr(
        lc, "time", SimpleNamespace(monotonic=lambda: now, time=lambda: now, sleep=advance)
    )
    monkeypatch.setattr(lc, "terminate_backend", lambda proc, launch: setattr(proc, "end", now))
    return lc, simulate, launches


@pytest.mark.parametrize(("command", "previous"), [("open", "new"), ("start", "stopped")])
def test_supervisor_launch_without_terminal(supervisor, monkeypatch, command, previous):
    lc, _, _ = supervisor
    lc.write("state.json", {"state": previous})

    def launch(args, *, creationflags, stdin, stdout, stderr, **kwargs):
        assert args[4:6] == ["supervise", command]
        assert creationflags == (
            sp.CREATE_NO_WINDOW | sp.CREATE_NEW_PROCESS_GROUP | sp.CREATE_BREAKAWAY_FROM_JOB
        )
        assert stdin == sp.DEVNULL and kwargs["close_fds"]
        assert stderr is stdout and Path(stdout.name) == lc.paths.log("backend.log")
        lc.write("state.json", {"state": "running", "launch": "first"})

    monkeypatch.setattr(lc.sp, "Popen", launch)
    lc.control(command)
    assert lc.state()["state"] == "running"


@pytest.mark.parametrize(("duration", "ready"), [(0, False), (21, False), (90, False), (21, True)])
def test_exhaustion(supervisor, duration, ready):
    lc, simulate, launches = supervisor
    state = simulate(*[(duration, ready, None)] * 4)
    assert state["state"] == "failed" and len(state["failures"]) == len(launches) == 4
    assert "reset" in state["reason"]
    if duration == 90:
        assert "timeout" in state["reason"]
    assert simulate() == state
    lc.control("reset")
    assert lc.state()["state"] == "stopped"


FAIL = (0, False, None)
STOP = (0, False, "stop")


def test_budget_survives_stop_and_explicit_restart(supervisor):
    lc, simulate, launches = supervisor
    stopped = simulate(FAIL, FAIL, (1, False, "restart"), STOP)
    assert stopped["state"] == "stopped" and len(stopped["failures"]) == 2
    lc.supervise(False)
    lc.supervise(True, expected_launch="superseded")
    assert len(launches) == 4
    assert simulate(FAIL, FAIL)["state"] == "failed"
    assert len(launches) == 6


def test_continuous_readiness_restores_budget(supervisor):
    _, simulate, _ = supervisor
    stopped = simulate(FAIL, FAIL, FAIL, (61, True, None), STOP)
    assert stopped["state"] == "stopped" and len(stopped["failures"]) == 1


@pytest.mark.parametrize("status", ["starting", "running", "recovering"])
def test_stale_state_pid_reuse_and_explicit_repair(supervisor, status):
    lc, simulate, launches = supervisor
    # A real, unrelated PID must neither be trusted nor signalled.
    lc.write(
        "state.json", dict(state=status, supervisor=os.getpid(), launch="old", failures=[1, 2])
    )
    before = lc.state()
    lc.control("open")
    assert lc.state() == before and not launches
    with pytest.raises(SystemExit, match="Supervisor missing"):
        lc.control("start")
    with lc.take_lock("supervisor"), pytest.raises(SystemExit, match="active"):
        lc.control("reset")
    with lc.take_lock("backend"), pytest.raises(SystemExit, match="owns"):
        lc.control("reset")
    assert lc.state() == before
    lc.control("reset")
    assert lc.state()["state"] == "stopped"
    assert simulate(FAIL, FAIL)["state"] == "failed"


def test_stop_abandoned_launch(supervisor):
    lc, _, _ = supervisor
    lc.write("state.json", {"state": "starting", "launch": "abandoned"})
    lc.control("stop")
    assert lc.action("abandoned") == "stop"
    lc.control("open")
    assert lc.state()["state"] == "stopped"
