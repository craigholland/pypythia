"""Disposable v1 peer for transport failure tests. Run as a child only."""

import os
import sys
import time
from pathlib import Path

from backend.workers.protocol import receive, send
from pythia_api.v1 import worker_pb2 as pb


def main(mode):
    first = receive(sys.stdin.buffer, pb.Command())
    if mode == "stall-start":
        Path(sys.argv[2]).write_text(str(os.getpid()))
        time.sleep(30)
    ready = pb.Reply(
        identity=first.identity,
        pid=os.getpid(),
        ready=pb.Ready(capabilities=["diagnostic", "input-ref"]),
    )
    if mode == "version":
        ready.identity.major += 1
    if mode == "type":
        ready.identity.worker_type = "gpu"
    if mode == "pid":
        ready.pid = int(sys.argv[2])
    if mode == "capability":
        ready.ready.ClearField("capabilities")
    if mode == "legacy":
        ready.ready.capabilities.remove("input-ref")
    send(sys.stdout.buffer, ready)
    last = None
    while True:
        cmd = receive(sys.stdin.buffer, pb.Command())
        reply = pb.Reply(identity=cmd.identity, pid=os.getpid())
        if cmd.HasField("shutdown"):
            reply.shutdown.SetInParent()
            send(sys.stdout.buffer, reply)
            return
        if mode == "silent":
            time.sleep(30)
        if mode in {"pulses", "slow"}:
            for _ in range(12):
                time.sleep(0.05)
                send(
                    sys.stdout.buffer,
                    pb.Reply(identity=cmd.identity, pid=os.getpid(), heartbeat=pb.Heartbeat()),
                )
        reply.result.CopyFrom(
            pb.Result(submission_id=cmd.diagnostic.submission_id, row_count=1, checksum=2)
        )
        if mode == "wrong-key":
            reply.result.submission_id = "old"
        if mode == "no-checksum":
            reply.result.ClearField("checksum")
        if mode == "oversize":
            reply.result.row_count = 2**63
        if mode == "wrong-pid":
            reply.pid += 1
        if mode == "dataset":
            reply.identity.dataset = "0" * 64
        if mode == "previous-instance":
            reply.identity.instance = sys.argv[2]
        if mode == "late" and last:
            send(sys.stdout.buffer, last)
        send(sys.stdout.buffer, reply)
        last = reply


if __name__ == "__main__":
    main(sys.argv[1])
