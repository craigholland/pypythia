"""Built-in diagnostic workers. Each process is bound to one immutable fixture."""

import os
import sys
import threading
from pathlib import Path

from backend.workers.protocol import MAJOR, receive, send
from pythia_api.v1 import worker_pb2 as pb


def prepare(kind: str, location: Path, version: str):
    """Lower process priority and load one verified fixture into bounded CPU or CUDA resources."""
    import psutil
    import pyarrow as pa

    from backend.market_data.fixture import load

    psutil.Process().nice(psutil.BELOW_NORMAL_PRIORITY_CLASS)
    pa.set_cpu_count(1)
    pa.set_io_thread_count(1)
    values = load(location, version)
    if kind == "gpu":
        import cupy as cp

        cp.get_default_memory_pool().set_limit(size=256 * 1024**2)
        values = cp.asarray(values)

    def compute():
        """Return the row count and exact integer sum of the process-bound fixture."""
        return len(values), int(values.sum().item())

    return compute


def pulse(done: threading.Event, identity):
    """Emit exchange-bound heartbeats until the computation signals completion."""
    while not done.wait(1):
        send(
            sys.stdout.buffer,
            pb.Reply(identity=identity, pid=os.getpid(), heartbeat=pb.Heartbeat()),
        )


def serve(kind: str):
    """Bind this pipe to the initialization identity and reject mismatched later commands."""
    first = receive(sys.stdin.buffer, pb.Command())
    binding = first.identity
    location = Path(first.initialize.read_path)
    if (
        first.WhichOneof("operation") != "initialize"
        or binding.major != MAJOR
        or binding.worker_type != kind
        or not binding.instance
        or not binding.exchange
        or not location.is_absolute()
    ):
        raise ValueError("Invalid worker initialization")
    compute = prepare(kind, location, binding.dataset)
    pid = os.getpid()
    ready = pb.Ready(capabilities=["diagnostic"])
    send(sys.stdout.buffer, pb.Reply(identity=binding, pid=pid, ready=ready))
    while True:
        command = receive(sys.stdin.buffer, pb.Command())
        identity = command.identity
        if not identity.exchange or identity.exchange == binding.exchange:
            raise ValueError("Missing or repeated exchange")
        binding.exchange = identity.exchange
        if identity != binding:
            raise ValueError("Worker binding changed")
        reply = pb.Reply(identity=identity, pid=pid)
        match command.WhichOneof("operation"):
            case "heartbeat":
                reply.heartbeat.SetInParent()
            case "shutdown":
                reply.shutdown.SetInParent()
                send(sys.stdout.buffer, reply)
                return
            case "diagnostic" if (
                command.diagnostic.submission_id and not command.diagnostic.input_ref
            ):
                done = threading.Event()
                beat = threading.Thread(target=pulse, args=(done, identity))
                beat.start()
                try:
                    rows, checksum = compute()
                finally:
                    done.set()
                    beat.join()
                reply.result.CopyFrom(
                    pb.Result(
                        submission_id=command.diagnostic.submission_id,
                        row_count=rows,
                        checksum=checksum,
                    )
                )
            case _:
                raise ValueError("Unsupported worker command")
        send(sys.stdout.buffer, reply)


def main():
    """Limit numerical threads before starting the selected built-in worker."""
    from backend.adapters.runtime import limit_threads

    limit_threads()
    (kind,) = sys.argv[1:]
    if kind not in ("cpu", "gpu"):
        raise ValueError("Unknown built-in type")
    serve(kind)
