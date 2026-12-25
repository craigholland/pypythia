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
    from backend.adapters.database import credentials, protect

    for folder in ("State", "Logs", "Credentials", "Config"):
        (tmp_path / "Runtime" / folder).mkdir(parents=True)

    protect(tmp_path / "Runtime" / "Credentials")
    credentials()
    lc.write("settings.json", {"phase": "active", "database": "research_v2"})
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


def test_renewal_preserves_existing_crash_budget(supervisor, monkeypatch):
    from datetime import timedelta

    lc, simulate, launches = supervisor
    now = lc.utc_now()
    monkeypatch.setattr(
        lc, "utc_now", lambda: now + timedelta(days=12 if len(launches) >= 2 else 0)
    )
    state = simulate(FAIL, (1, True, None), STOP)
    assert len(launches) == 3 and len(state["failures"]) == 1
    assert state["state"] == "stopped"


@pytest.mark.parametrize("first", ["renew", "stop"])
def test_explicit_stop_wins_the_drain_race(supervisor, monkeypatch, first):
    from datetime import timedelta

    lc, simulate, launches = supervisor
    now = lc.utc_now()
    pin = lc.paths.credential("tls.pem")
    before = pin.read_bytes()
    monkeypatch.setattr(lc, "utc_now", lambda: now + timedelta(days=12 if launches else 0))
    original = lc.request

    def race(launch, command):
        assert command == "renew"
        original(launch, first)
        original(launch, "stop" if first == "renew" else "renew")

    monkeypatch.setattr(lc, "request", race)
    stopped = simulate((1, True, None))
    assert stopped["state"] == "stopped" and len(launches) == 1
    assert lc.action(launches[0]) == "stop" and pin.read_bytes() == before
    lc.supervise(False)
    assert lc.state() == stopped and pin.read_bytes() == before


def test_stop_while_preparing_never_spawns(supervisor, monkeypatch):
    lc, simulate, launches = supervisor
    prepare = lc.loopback.prepare

    def cancel(now):
        assert lc.take_lock("supervisor") is None and lc.take_lock("backend") is None
        lc.request(lc.state()["launch"], "stop")
        return prepare(now)

    monkeypatch.setattr(lc.loopback, "prepare", cancel)
    stopped = simulate()
    assert stopped["state"] == "stopped" and not launches
    with pytest.raises(SystemExit, match="changed"):
        lc.request("old", "renew")


def test_backend_lock_excludes_renewal(supervisor, monkeypatch):
    from datetime import timedelta

    lc, simulate, launches = supervisor
    pin = lc.paths.credential("tls.pem")
    before = pin.read_bytes()
    future = lc.utc_now() + timedelta(days=15)
    monkeypatch.setattr(lc, "utc_now", lambda: future)
    with lc.take_lock("backend"):
        state = simulate()
    assert state["state"] == "failed" and state["failures"] == [] and not launches
    assert pin.read_bytes() == before
    lc.control("reset")
    assert simulate(STOP)["state"] == "stopped" and pin.read_bytes() != before


def test_preparation_error_is_sanitized(supervisor, monkeypatch):
    lc, simulate, launches = supervisor

    def broken(now):
        raise ValueError("sensitive parser diagnostics")

    monkeypatch.setattr(lc.loopback, "prepare", broken)
    failed = simulate()
    assert failed["state"] == "failed" and not launches
    assert "TLS" in failed["reason"] and "sensitive" not in str(failed)
    assert "sensitive" not in lc.paths.log(f"{os.getpid()}.jsonl").read_text()


def test_renewal_waits_for_operator_and_retries_io(supervisor, monkeypatch):
    from datetime import timedelta

    lc, simulate, launches = supervisor
    now = lc.utc_now()
    monkeypatch.setattr(lc, "utc_now", lambda: now + timedelta(days=12 if launches else 0))
    attempt = 0
    request = lc.request

    def interrupt(launch, command):
        nonlocal attempt
        attempt += 1
        if attempt == 1:
            with lc.take_lock("intent"):
                request(launch, command)
                assert lc.action(launch) is None
        elif attempt == 2:
            raise PermissionError
        else:
            request(launch, command)

    monkeypatch.setattr(lc, "request", interrupt)
    state = simulate((7, True, None), STOP)
    assert state["state"] == "stopped" and not state["failures"]
    assert attempt == 3 and len(launches) == 2
