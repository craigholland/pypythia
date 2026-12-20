"""Thin gRPC application host for a diagnostic vertical slice."""

import os
import sys
import threading
import time
import traceback
from pathlib import Path

import grpc
import psycopg

from pythia_api.v1 import platform_pb2 as pb
from pythia_api.v1 import platform_pb2_grpc as api

from . import ledger
from .native import contain, take_lock
from .processes import Pool, Provider
from .research import Diagnostic
from .rpc import MAJOR, authenticate, serve
from .runtime import HOME, connection, event, read, write


class Platform(api.PlatformServicer):
    def __init__(self):
        flag = os.getenv("ENABLE_PYTHIA_CORE", "false").lower()
        if flag not in ("true", "false"):
            raise ValueError("ENABLE_PYTHIA_CORE must be true or false")
        self.enabled = flag == "true"
        self.dataset = (HOME / "dataset").read_text()
        self.pool = Pool(self.enabled)
        self.provider = Provider()
        self.lock = threading.Lock()
        self.draining = False

    def health(self):
        with self.lock:
            cpu = [w.pid for w in self.pool.of_kind("cpu")]
            gpu = [w.pid for w in self.pool.of_kind("gpu")]
        try:
            with connection() as db:
                db.execute("SELECT 1 FROM diagnostics LIMIT 1")
            ready = True
        except psycopg.Error:
            ready = False
        return pb.Health(
            launch=os.environ["PYPYTHIA_LAUNCH"],
            contract_major=MAJOR,
            backend_pid=os.getpid(),
            supervisor_pid=int(os.environ["PYPYTHIA_SUPERVISOR"]),
            cpu_pids=cpu,
            gpu_pid=gpu[0] if gpu else 0,
            gpu_configured=Path(os.getenv("PYPYTHIA_GPU_PYTHON", "")).is_file(),
            provider_enabled=self.enabled,
            provider_ready=bool(self.provider.features),
            provider_status=self.provider.reason,
            features=["diagnostic", *self.provider.features],
            dataset=self.dataset,
            database_ready=ready,
        )

    def GetHealth(self, request, context):
        authenticate(context)
        return self.health()

    def check_launch(self, context):
        authenticate(context)
        if (
            dict(context.invocation_metadata()).get("x-pythia-launch")
            != os.environ["PYPYTHIA_LAUNCH"]
        ):
            context.abort(grpc.StatusCode.FAILED_PRECONDITION, "Backend changed. Refresh status.")

    def SetGpu(self, request, context):
        self.check_launch(context)
        with self.lock:
            if self.draining:
                context.abort(grpc.StatusCode.UNAVAILABLE, "Draining")
            active = self.pool.of_kind("gpu")
            if request.enabled and not active:
                try:
                    self.pool.add("gpu")
                except KeyError, ValueError, OSError:
                    context.abort(
                        grpc.StatusCode.FAILED_PRECONDITION, "Check PYPYTHIA_GPU_PYTHON and CUDA"
                    )
            elif not request.enabled and active:
                active[0].close()
                self.pool.workers.remove(active[0])
        return self.health()

    def compute(self, executor):
        with self.lock:
            if self.draining:
                raise RuntimeError("Draining")
            if executor.startswith("extension") and executor not in self.provider.features:
                raise RuntimeError("Required capability unavailable")
            return self.pool.compute(executor)

    def SubmitDiagnostic(self, request, context):
        self.check_launch(context)
        task = Diagnostic(request.submission_id, request.dataset, request.executor)
        try:
            task.validate(self.dataset)
            rows, checksum, pid = ledger.submit(task, self.compute)
        except ValueError as exc:
            context.abort(grpc.StatusCode.INVALID_ARGUMENT, str(exc))
        except RuntimeError as exc:
            context.abort(grpc.StatusCode.UNAVAILABLE, str(exc))
        except psycopg.Error:
            context.abort(
                grpc.StatusCode.UNAVAILABLE, "Database unavailable. Retry with the same ID."
            )
        return pb.Receipt(submission_id=task.key, row_count=rows, checksum=checksum, worker_pid=pid)

    def run(self):
        cfg = read("settings.json")
        count = cfg["workers"]
        if not isinstance(count, int) or not 1 <= count <= 4:
            raise ValueError("Configure one to four CPU workers")
        if self.enabled:
            self.provider.start()
        for _ in range(count):
            self.pool.add("cpu")
        server = serve(self, api.add_PlatformServicer_to_server, cfg["port"])
        event("ready")
        write("ready.json", {"launch": os.environ["PYPYTHIA_LAUNCH"]})
        try:
            while True:
                if (HOME / "intent.json").exists() and read("intent.json")["launch"] == os.environ[
                    "PYPYTHIA_LAUNCH"
                ]:
                    break
                if self.enabled:
                    self.provider.poll()
                with self.lock:
                    self.pool.reconcile()
                time.sleep(0.1)
        finally:
            self.draining = True
            server.stop(5).wait()
            event("drained")


def main():
    lock = take_lock("backend")
    if not lock:
        raise ValueError("Another backend holds the runtime lock")
    # A delayed child from before an operator reset cannot take over a new launch.
    current = read("state.json")
    if current["state"] != "starting" or current["launch"] != os.environ["PYPYTHIA_LAUNCH"]:
        return
    contain()
    service = Platform()
    try:
        service.run()
    finally:
        service.pool.close()
        service.provider.close()


if __name__ == "__main__":
    try:
        main()
    except (ValueError, ImportError, KeyError, FileNotFoundError) as exc:
        traceback.print_exc()
        write("rejection.json", {"launch": os.environ["PYPYTHIA_LAUNCH"], "reason": str(exc)})
        sys.exit(78)
