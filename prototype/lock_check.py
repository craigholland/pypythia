"""P08. Ask the operator to lock the session AFTER arm exits. No running driver needed."""

import sys
import time

from common import HOME, call, read, write
from native import session_state
from verify import cli, configure, events, finish, record, run, stop, submit, until


def arm():
    assert session_state() == "unlocked"
    configure(2)
    d = cli("start")
    (HOME / "pace").touch()
    keys = [submit(f"lock{i}", 1500, 8, "paced") for i in range(2)]
    until(lambda: all(run(k)["done"] >= 1 for k in keys))
    t = time.time()
    write(
        "lock-case.json",
        {
            "start": t,
            "expire": t + 390,
            "supervisor": d["supervisor"],
            "pid": d["pid"],
            "runs": keys,
        },
    )
    write("fault.json", ["locked", ""])
    record("P08-armed", **read("lock-case.json"))


def clear():
    for file in ("pace", "fault.json"):
        (HOME / file).unlink(missing_ok=True)


def check():
    config = read("lock-case.json")
    assert session_state() == "unlocked"
    stream = [x for x in events() if x["at"] >= config["start"]]
    fail = next(x for x in stream if x["event"] == "injected_exit" and x["stage"] == "locked")
    reboot = next(x for x in stream if x["event"] == "ready" and x["at"] > fail["at"])
    unlock = next(
        x
        for x in stream
        if x["event"] == "session" and x["status"] == "unlocked" and x["at"] > reboot["at"]
    )
    samples = [
        x
        for x in stream
        if x["event"] == "batch" and x["session"] == "locked" and x["at"] < unlock["at"]
    ]
    before, after = (
        [sum(x["run"] == key and x["pid"] == pid for x in samples) for key in config["runs"]]
        for pid in [fail["pid"], reboot["pid"]]
    )
    assert min(before + after) > 0
    d = cli("status")
    assert d["pid"] == reboot["pid"] != config["pid"] and d["supervisor"] == config["supervisor"]
    clear()
    a, b = [finish(key) for key in config["runs"]]
    assert a["ranking"] == b["ranking"]
    record(
        "P08",
        original=fail["pid"],
        replacement=d["pid"],
        supervisor=d["supervisor"],
        locked_commits_before=before,
        locked_commits_after=after,
        seconds=reboot["at"] - fail["at"],
        score=a["score"],
        completed=[a["done"], b["done"]],
    )
    stop()


if __name__ == "__main__":
    assert __debug__ and read("settings.json")["tests"]
    if sys.argv[1] == "arm":
        arm()
    elif sys.argv[1] == "check":
        check()
    elif sys.argv[1] == "disarm":
        clear()
        for key in read("lock-case.json")["runs"]:
            if run(key)["state"] == "active":
                call("cancel", key)
        stop()
