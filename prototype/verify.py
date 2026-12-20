"""Live synthetic checks on a dedicated disposable PROBE_HOME. Never restarts a failed backend."""

import json
import os
import subprocess as sp
import sys
import threading
import time
import uuid

import grpc
import psutil

from common import HERE, HOME, call, connection, read, write

BIN = HERE / "desktop/target/debug/pythia-probe.exe"
PREFIX = uuid.uuid4().hex[:8] + "-"


def record(case, **data):
    item = dict(at=time.time(), case=case, **data)
    print(json.dumps(item), flush=True)
    with (HOME / "checks.jsonl").open("a") as f:
        print(json.dumps(item), file=f)


def events():
    rows = []
    for path in HOME.glob("[0-9]*.jsonl"):
        for line in path.read_text().splitlines():
            try:
                rows.append(json.loads(line))
            except json.JSONDecodeError:
                pass
    return sorted(rows, key=lambda x: x["at"])


def until(f, seconds=25):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        try:
            x = f()
            if x:
                return x
        except grpc.RpcError, FileNotFoundError:
            pass
        time.sleep(0.06)
    raise AssertionError(f"timed out at {f.__code__.co_firstlineno}")


def configure(n):
    write("settings.json", read("settings.json") | {"workers": n})


def cli(*args):
    return json.loads(sp.check_output([BIN, *args], timeout=45))


def status():
    return call(timeout=1)


def run(ident):
    return call("status", ident, timeout=2)["runs"][0]


def finish(ident):
    until(lambda: run(ident)["state"] == "done", 60)
    item = run(ident)
    assert item["total"] == item["done"] == len(item["ranking"])
    return item


def submit(name, total=48, work=190, mode="cpu"):
    ident = PREFIX + name
    call("submit", ident, total, work, mode)
    return ident


def processes(d):
    return [d["pid"], d["supervisor"]] + [w["pid"] for w in d["workers"]]


def stop():
    d = call("stop")
    until(lambda: all(not psutil.pid_exists(i) for i in processes(d)))
    time.sleep(0.6)
    assert not any(psutil.pid_exists(i) for i in processes(d))
    record("P16 P25", exited=processes(d))


def kill(d, pid):
    assert read("settings.json")["tests"] and d["supervisor"] == read("supervisor.json")["pid"]
    proc = psutil.Process(pid)
    assert pid in [d["pid"]] + [w["pid"] for w in d["workers"]]
    assert d["supervisor"] in [p.pid for p in proc.parents()]
    assert proc.name().lower() in ("python.exe", "python3.15.exe")
    proc.kill()
    proc.wait(5)


def wait_recovery(old, started):
    # Only sends status RPCs. No launch path here.
    d = until(lambda: d if (d := status())["pid"] != old["pid"] else None)
    assert d["supervisor"] == old["supervisor"]
    until(lambda: all(not psutil.pid_exists(w["pid"]) for w in old["workers"]))
    record(
        "P12",
        old=old["pid"],
        new=d["pid"],
        supervisor=d["supervisor"],
        seconds=time.time() - started,
    )
    return d


def desktop(mode):
    return sp.Popen(
        [BIN, "desktop"],
        stdout=sp.PIPE,
        stderr=sp.STDOUT,
        text=True,
        env=os.environ
        | {
            "PROBE_DESKTOP_TEST": mode,
            "PROBE_LAUNCH_SOURCE": "desktop",
            "WEBVIEW2_USER_DATA_FOLDER": str(HOME / "webview"),
        },
    )


def observe(p):
    lines = []

    def watch():
        for line in p.stdout:
            lines.append(line)
            if line.startswith("WEBVIEW "):
                break

    thread = threading.Thread(target=watch, daemon=True)
    thread.start()
    thread.join(45)
    assert lines and lines[-1].startswith("WEBVIEW "), lines
    d = json.loads(lines[-1][8:])
    assert "error" not in d, d
    return d


def clients():
    configure(2)
    then = time.time()
    p = desktop("close")
    time.sleep(0.45)
    cli_result = cli("start")
    d = observe(p)
    assert p.wait(timeout=10) == 0
    assert cli_result["pid"] == d["pid"] and not d["extension"]
    ident = d["runs"][0]["id"]
    first = run(ident)["done"]
    until(lambda: run(ident)["done"] > first + 2)
    starts = [e for e in events() if e["at"] > then and e["event"] == "supervisor_start"]
    boots = [e for e in events() if e["at"] > then and e["event"] == "boot"]
    assert len(starts) == len(boots) == 1
    record(
        "P02 P03 P05",
        pid=d["pid"],
        supervisors=starts,
        boots=len(boots),
        run=ident,
        after_close=first,
        later=run(ident)["done"],
    )
    for token in ("", "wrong-token"):
        try:
            call(token=token)
        except grpc.RpcError as e:
            assert e.code() == grpc.StatusCode.UNAUTHENTICATED
        else:
            raise AssertionError("unprotected")
    record("P04", valid=cli("status")["pid"], rejected=2)
    call("cancel", ident)
    stop()
    p = desktop("stay")
    d = observe(p)
    key = d["runs"][0]["id"]
    p.kill()
    p.wait(timeout=10)
    k = run(key)["done"]
    time.sleep(0.9)
    again = cli("status", key)
    assert again["pid"] == d["pid"] and again["runs"][0]["done"] > k
    record(
        "P06 P09", desktop=p.pid, backend=d["pid"], before=k, after=again["runs"][0]["done"], id=key
    )
    call("cancel", key)
    stop()
    # Own an actual transient Windows console. The terminal and both CLI invocations exit.
    startup = sp.STARTUPINFO()
    startup.dwFlags |= sp.STARTF_USESHOWWINDOW
    startup.wShowWindow = 0
    key = PREFIX + "console"
    res = sp.run(
        [
            "powershell.exe",
            "-NoProfile",
            "-NonInteractive",
            "-Command",
            f"& '{BIN}' start | Out-Null; & '{BIN}' submit {key} 100 300",
        ],
        creationflags=sp.CREATE_NEW_CONSOLE,
        startupinfo=startup,
        timeout=45,
        check=True,
        text=True,
        capture_output=True,
    )
    console = json.loads(res.stdout)
    until(lambda: run(key)["done"] >= 5)
    again = status()
    assert again["pid"] == console["pid"]
    record("P07", pid=again["pid"], exit=res.returncode, committed=run(key)["done"])
    call("cancel", key)
    stop()


def crashes():
    configure(2)
    d = cli("start")
    key = PREFIX + "retry"
    write("fault.json", ["accepted", key])
    then = time.time()
    try:
        call("submit", key, 48, 190, "cpu")
    except grpc.RpcError as e:
        reason = e.code().name
    else:
        raise AssertionError("unexpected submit acknowledgement")
    d = wait_recovery(d, then)
    call("submit", key, 48, 190, "cpu")
    try:
        call("submit", key, 49, 190, "cpu")
    except grpc.RpcError as e:
        assert e.code() == grpc.StatusCode.INVALID_ARGUMENT
    else:
        raise AssertionError("ID collision accepted")
    ref = finish(key)
    with connection() as c:
        assert c.execute("select count(*) from runs where id=%s", (key,)).fetchone() == (1,)
        assert c.execute("select count(*) from batches where run_id=%s", (key,)).fetchone() == (48,)
    record("P10", run=key, reply=reason, score=ref["score"], conflict="rejected", rows=48)
    stop()
    for step in ("calculated", "in-transaction", "committed"):
        d = cli("start")
        key = submit(step)
        until(lambda key=key: run(key)["done"] >= 4)
        before = run(key)["done"]
        then = time.time()
        write("fault.json", [step, key])
        d = wait_recovery(d, then)
        item = finish(key)
        assert item["ranking"] == ref["ranking"] and item["score"] == ref["score"]
        with connection() as c:
            preserved = c.execute(
                "select count(*) from batches where run_id=%s and extract(epoch from committed)<%s",
                (key, then),
            ).fetchone()[0]
        assert preserved >= before
        record(
            "P13 P14",
            stage=step,
            preserved=preserved,
            attempts=item["attempts"],
            total=item["done"],
            score=item["score"],
        )
        stop()
    d = cli("start")
    key = submit("terminated", 96, 280)
    other = submit("parallel", 96, 280)
    until(lambda: run(key)["done"] >= 3 and run(other)["done"] >= 3)
    before = run(other)["done"]
    with connection() as db:
        pid = until(
            lambda: db.execute(
                "select owner from batches where run_id=%s and owner is not null", (key,)
            ).fetchone()
        )[0]
    kill(d, pid)
    until(lambda: pid not in processes(status()))
    result = finish(key)
    other_result = finish(other)
    assert result["ranking"] == other_result["ranking"] and status()["pid"] == d["pid"]
    record(
        "P11 P18",
        worker=pid,
        backend=d["pid"],
        before_other=before,
        after_other=other_result["done"],
        attempts=result["attempts"],
        other_attempts=other_result["attempts"],
        score=result["score"],
    )
    stop()


def controls():
    d = cli("start")
    ident = submit("paused", 80)
    cancel = submit("cancel", 70)
    until(lambda: run(ident)["done"] >= 2)
    call("pause", ident)
    call("cancel", cancel)
    time.sleep(0.45)
    before = [run(i)["done"] for i in (ident, cancel)]
    call("restart")
    until(lambda: status()["pid"] != d["pid"])
    assert status()["supervisor"] == d["supervisor"]
    time.sleep(0.5)
    assert [run(i)["done"] for i in (ident, cancel)] == before
    assert run(ident)["state"] == "paused" and run(cancel)["state"] == "cancelled"
    call("resume", ident)
    assert finish(ident)["done"] == 80
    record(
        "intentional",
        paused=before[0],
        cancelled=before[1],
        resumed=80,
        original=d["pid"],
        new=status()["pid"],
    )
    poison = submit("poison", 1, 1, "poison")
    until(lambda: run(poison)["state"] == "failed")
    good = finish(submit("healthy", 8))
    assert run(poison)["attempts"] == 2
    record("quarantine", poison=run(poison), fresh=good["done"])
    stop()
    then = time.time()
    d = cli("start")
    for n in range(4):
        stamp = time.time()
        kill(d, d["pid"])
        if n < 3:
            d = wait_recovery(d, stamp)
    until(lambda: (HOME / "failed.json").exists() and not psutil.pid_exists(d["supervisor"]))
    time.sleep(2)
    boots = [i["pid"] for i in events() if i["at"] > then and i["event"] == "boot"]
    assert len(boots) == 4
    record("P15", boots=boots, diagnostic=read("failed.json"))
    sp.run([sys.executable, "lifecycle.py", "reset"], check=True)


def quiet():
    """Kill one busy backend. All clients stay away for the entire recovery interval."""
    configure(2)
    d = cli("start")
    keys = [submit("quiet" + str(i), 48, 190) for i in range(2)]
    until(lambda: all(run(k)["done"] >= 2 for k in keys))
    before = [run(k)["done"] for k in keys]
    stamp = time.time()
    kill(d, d["pid"])
    time.sleep(9)
    reconnect = time.time()
    with connection() as db:
        counts = [
            db.execute("SELECT count(result) FROM batches WHERE run_id=%s", (k,)).fetchone()[0]
            for k in keys
        ]
    new = status()
    assert new["pid"] != d["pid"] and d["supervisor"] == new["supervisor"]
    recent = cli("history")["events"]
    assert any(entry[1] == "unexpected_exit" for entry in recent)
    assert counts == [48, 48] and finish(keys[0])["ranking"] == finish(keys[1])["ranking"]
    record(
        "unattended",
        killed=d["pid"],
        replacement=new["pid"],
        supervisor=d["supervisor"],
        at_kill=stamp,
        reconnect=reconnect,
        keys=keys,
        before=before,
        after=counts,
    )
    stop()


def main():
    assert read("settings.json")["tests"] and __debug__
    for name in sys.argv[1:]:
        {"clients": clients, "crashes": crashes, "controls": controls, "quiet": quiet}[name]()


if __name__ == "__main__":
    main()
