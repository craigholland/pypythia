"""Translate authenticated platform calls into diagnostic operations."""

import os
from pathlib import Path

import grpc
import psycopg

from pythia_api.v1 import platform_pb2 as pb
from pythia_api.v1 import platform_pb2_grpc as api

from ..adapters import ledger
from ..adapters.rpc import MAJOR, authenticate
from ..domain.diagnostic import Diagnostic
from ..research_engine.engine import Draining, Engine


class Platform(api.PlatformServicer):
    def __init__(self, engine: Engine):
        self.engine = engine

    def health(self):
        cpu, gpu = self.engine.worker_pids()
        ready = ledger.ready()
        return pb.Health(
            launch=os.environ["PYPYTHIA_LAUNCH"],
            contract_major=MAJOR,
            backend_pid=os.getpid(),
            supervisor_pid=int(os.environ["PYPYTHIA_SUPERVISOR"]),
            cpu_pids=cpu,
            gpu_pid=gpu[0] if gpu else 0,
            gpu_configured=Path(os.getenv("PYPYTHIA_GPU_PYTHON", "")).is_file(),
            provider_enabled=self.engine.enabled,
            provider_ready=bool(self.engine.provider.features),
            provider_status=self.engine.provider.reason,
            features=["diagnostic", *self.engine.provider.features],
            dataset=self.engine.dataset,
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
        try:
            self.engine.set_gpu(request.enabled)
        except Draining as exc:
            context.abort(grpc.StatusCode.UNAVAILABLE, str(exc))
        except ValueError as exc:
            context.abort(grpc.StatusCode.FAILED_PRECONDITION, str(exc))
        return self.health()

    def SubmitDiagnostic(self, request, context):
        self.check_launch(context)
        task = Diagnostic(request.submission_id, request.dataset, request.executor)
        try:
            rows, checksum, pid = self.engine.submit(task)
        except ValueError as exc:
            context.abort(grpc.StatusCode.INVALID_ARGUMENT, str(exc))
        except RuntimeError as exc:
            context.abort(grpc.StatusCode.UNAVAILABLE, str(exc))
        except psycopg.Error:
            context.abort(
                grpc.StatusCode.UNAVAILABLE, "Database unavailable. Retry with the same ID."
            )
        return pb.Receipt(submission_id=task.key, row_count=rows, checksum=checksum, worker_pid=pid)
