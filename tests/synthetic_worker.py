"""Independent, isolated v1 peer. No backend package or public Python path."""

import hashlib
import importlib.util
import io
import json
import os
import sys
import time
from pathlib import Path

import pyarrow.parquet as pq
import synthetic_checksum

from pythia_api.v1 import worker_pb2 as pb


def command():
    size = int.from_bytes(sys.stdin.buffer.read(4), "little")
    assert 0 < size <= 65536
    return pb.Command.FromString(sys.stdin.buffer.read(size))


def respond(reply):
    data = reply.SerializeToString()
    sys.stdout.buffer.write(len(data).to_bytes(4, "little") + data)
    sys.stdout.buffer.flush()


def main():
    assert importlib.util.find_spec("backend") is None
    init = command()
    binding = init.identity
    expected = "extension-gpu" if sys.argv[2:] == ["gpu"] else "extension"
    assert binding.major == 1 and binding.worker_type == expected
    path = Path(init.initialize.read_path)
    data = path.read_bytes()
    assert hashlib.sha256(data).hexdigest() == binding.dataset
    values = pq.read_table(io.BytesIO(data), columns=["x"]).column("x").to_numpy()
    pid = os.getpid()
    proof = dict(
        executable=sys.executable,
        base=sys._base_executable,
        pid=pid,
        path=str(path),
        version=binding.dataset,
        dependency=synthetic_checksum.__file__,
    )
    Path(sys.argv[1]).write_text(json.dumps(proof))
    hold = Path(sys.argv[1]).with_suffix(".hold")
    if hold.exists():
        hold.with_suffix(".waiting").touch()
        while hold.exists():
            time.sleep(0.05)
    respond(
        pb.Reply(
            identity=binding, pid=pid, ready=pb.Ready(capabilities=["diagnostic", "input-ref"])
        )
    )
    while True:
        request = command()
        binding.exchange = request.identity.exchange
        assert request.identity == binding
        reply = pb.Reply(identity=binding, pid=pid)
        match request.WhichOneof("operation"):
            case "heartbeat":
                reply.heartbeat.SetInParent()
            case "diagnostic":
                ref = request.diagnostic.input_ref
                with Path(sys.argv[1]).with_suffix(".dispatch").open("a") as log:
                    print(request.diagnostic.submission_id, ref.hex(), file=log)
                while Path(sys.argv[1]).with_suffix(".pause").exists():
                    respond(pb.Reply(identity=binding, pid=pid, heartbeat=pb.Heartbeat()))
                    time.sleep(0.05)
                reply.result.CopyFrom(
                    pb.Result(
                        submission_id=request.diagnostic.submission_id,
                        row_count=len(values),
                        checksum=synthetic_checksum.total(values) + len(ref),
                    )
                )
            case "shutdown":
                reply.shutdown.SetInParent()
                respond(reply)
                return
            case _:
                raise AssertionError("Unexpected command")
        respond(reply)


if __name__ == "__main__":
    main()
