"""One pipe owner per process. Failed exchanges permanently retire that pipe."""

import secrets
import subprocess
import threading
import time
from concurrent.futures import CancelledError, ThreadPoolExecutor, wait
from pathlib import Path

import pywintypes

from pythia_api.v1 import worker_pb2 as pb

from ..adapters.runtime import event
from .launch import Child
from .protocol import MAJOR, receive, send

HEARTBEAT = 3.0
DIAGNOSTIC = 10.0
FAILURES = (OSError, RuntimeError, pywintypes.error)


class Unavailable(RuntimeError):
    """This pipe could not be reserved. No command was sent."""


class Worker:
    def __init__(
        self,
        kind: str,
        argv: list[str],
        version: str,
        location: Path,
        *,
        cancel: threading.Event | None = None,
    ):
        self.kind = kind
        self.version = version
        self.instance = secrets.token_hex(16)
        self.pid = 0
        self.closing = False
        self.retiring = False
        self.owner = threading.Lock()
        try:
            self.child = Child(argv)
        except (OSError, pywintypes.error) as exc:
            raise ValueError(f"Unable to launch and contain {kind} worker") from exc
        # Keep *writes* under the deadline too, even if a child stops reading.
        self.io = ThreadPoolExecutor(max_workers=1)
        try:
            init = pb.Initialize(read_path=str(location))
            ready = self._exchange(pb.Command(initialize=init), "ready", 20, cancel)
            if "diagnostic" not in ready.ready.capabilities:
                raise RuntimeError("Missing diagnostic capability")
            if kind.startswith("extension") and "input-ref" not in ready.ready.capabilities:
                raise RuntimeError("Missing provider input reference support")
            self.pid = ready.pid
            event("worker_started", kind=kind, child=self.pid, launcher=self.child.proc.pid)
        except CancelledError:
            self._dispose()
            raise
        except Exception as exc:
            self._dispose()
            raise ValueError(
                f"{kind} worker startup failed. Check its command and protocol."
            ) from exc

    def _transfer(self, command: pb.Command | None):
        proc = self.child.proc
        assert proc.stdin and proc.stdout
        if command is not None:
            send(proc.stdin, command)
        return receive(proc.stdout, pb.Reply())

    def _exchange(
        self,
        command: pb.Command,
        expected: str,
        timeout: float,
        cancel: threading.Event | None = None,
    ):
        command.identity.CopyFrom(
            pb.Identity(
                major=MAJOR,
                instance=self.instance,
                exchange=secrets.token_hex(16),
                worker_type=self.kind,
                dataset=self.version,
            )
        )
        deadline = time.monotonic() + timeout
        pending = self.io.submit(self._transfer, command)
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("Worker deadline exceeded")
            if cancel is not None:
                if cancel.is_set() and not pending.done():
                    raise CancelledError
                if not wait([pending], timeout=min(remaining, 0.1)).done:
                    continue
            reply = pending.result(min(remaining, HEARTBEAT) if expected == "result" else remaining)
            if time.monotonic() > deadline:
                raise TimeoutError("Worker deadline exceeded")
            if reply.identity != command.identity or (self.pid and reply.pid != self.pid):
                raise RuntimeError("Unrelated worker reply")
            outcome = reply.WhichOneof("outcome")
            if expected == "result" and outcome == "heartbeat":
                pending = self.io.submit(self._transfer, None)
                continue
            if expected != outcome or (
                expected != "shutdown" and not self.child.contains(reply.pid)
            ):
                raise RuntimeError("Unexpected worker reply or process")
            self.next_ping = time.monotonic() + 5
            return reply

    @property
    def available(self):
        return not self.closing and not self.retiring and not self.owner.locked()

    def check(self, key: str, input_ref: bytes = b""):
        if not self.owner.acquire(blocking=False):
            raise Unavailable("Worker busy")
        try:
            if self.closing or self.retiring:
                raise Unavailable("Worker retiring")
            request = pb.Command(diagnostic=pb.Diagnostic(submission_id=key, input_ref=input_ref))
            result = self._exchange(request, "result", DIAGNOSTIC).result
            if (
                self.retiring
                or result.submission_id != key
                or not 0 < result.row_count < 2**63
                or not result.HasField("checksum")
                or result.checksum >= 2**63
            ):
                raise RuntimeError("Invalid diagnostic result")
            return result.row_count, result.checksum, self.pid
        except Unavailable:
            raise
        except FAILURES as exc:
            self.retiring = True
            raise RuntimeError("Worker interrupted. Retry the saved request.") from exc
        finally:
            self.owner.release()

    def healthy(self) -> bool:
        if not self.owner.acquire(blocking=False):
            return True  # An assignment has its own heartbeat and hard deadline.
        try:
            if self.retiring or self.child.proc.poll() is not None:
                self.retiring = True
                return False
            if time.monotonic() >= self.next_ping:
                self._exchange(pb.Command(heartbeat=pb.Heartbeat()), "heartbeat", HEARTBEAT)
            return True
        except FAILURES:
            self.retiring = True
            return False
        finally:
            self.owner.release()

    def _dispose(self):
        self.retiring = True
        self.child.terminate()
        self.io.shutdown(cancel_futures=True)
        self.child.close_pipes()

    def close(self) -> bool:
        """Drain this pipe and report a loss that preceded intentional shutdown."""
        # A snapshot taken before removal must not start another exchange.
        # Let the current owner finish and determine if the pipe is still safe.
        self.closing = True
        with self.owner:
            lost = self.retiring or self.child.proc.poll() is not None
            if not lost:
                try:
                    self._exchange(pb.Command(shutdown=pb.Shutdown()), "shutdown", 1)
                    self.child.proc.wait(timeout=1)
                except (*FAILURES, subprocess.TimeoutExpired):
                    pass
            self._dispose()
            return lost
