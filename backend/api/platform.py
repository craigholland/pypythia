"""Translate authenticated platform calls into diagnostic operations."""

import os

import grpc
import psycopg

from pythia_api.v1 import platform_pb2 as pb
from pythia_api.v1 import platform_pb2_grpc as api

from ..adapters import ledger
from ..adapters.provider import Session
from ..adapters.rpc import MAJOR, authenticate, require_metadata
from ..domain.diagnostic import Diagnostic
from ..research_engine.engine import Draining, Engine


class Platform(api.PlatformServicer):
    def __init__(self, engine: Engine):
        self.engine = engine

    def health(self):
        pids, issues = self.engine.pool.inventory()
        ready = ledger.ready()
        features = self.engine.provider.features
        return pb.Health(
            launch=os.environ["PYPYTHIA_LAUNCH"],
            contract_major=MAJOR,
            backend_pid=os.getpid(),
            supervisor_pid=int(os.environ["PYPYTHIA_SUPERVISOR"]),
            cpu_pids=pids.get("cpu", []),
            gpu_pid=pids["gpu"][0] if pids.get("gpu") else 0,
            gpu_enabled="gpu" in pids,
            worker_recovery=[
                pb.WorkerRecovery(
                    worker_type=kind, reason=reason, retry_after_seconds=seconds, available=active
                )
                for kind, reason, seconds, active in issues
            ],
            gpu_configured="gpu" in self.engine.pool.commands,
            provider_enabled=self.engine.enabled,
            provider_ready=bool(features),
            provider_status=self.engine.provider.reason,
            features=["diagnostic", *features],
            dataset=self.engine.dataset,
            database_ready=ready,
        )

    def GetHealth(self, request, context):
        authenticate(context)
        return self.health()

    def check_launch(self, context):
        authenticate(context)
        require_metadata(
            context,
            "x-pythia-launch",
            os.environ["PYPYTHIA_LAUNCH"].encode(),
            grpc.StatusCode.FAILED_PRECONDITION,
            "Backend changed. Refresh status.",
        )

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
        return submit(self.engine, task, context)


class Gateway(api.ProviderGatewayServicer):
    """Only the negotiated provider may call this service."""

    def __init__(self, engine: Engine):
        self.engine = engine

    def SubmitDiagnostic(self, request, context):
        session = self.engine.provider.active
        if session is None:
            return context.abort(grpc.StatusCode.UNAUTHENTICATED, "No active provider")
        require_metadata(
            context, "authorization", session.token.encode(), grpc.StatusCode.UNAUTHENTICATED
        )
        require_metadata(
            context, "x-pythia-launch", session.launch.encode(), grpc.StatusCode.FAILED_PRECONDITION
        )
        require_metadata(
            context,
            "x-pythia-instance",
            session.instance.encode(),
            grpc.StatusCode.FAILED_PRECONDITION,
        )
        task = Diagnostic(
            request.submission_id, request.dataset, request.worker_type, request.input_ref
        )
        return submit(self.engine, task, context, session)


def submit(engine: Engine, task: Diagnostic, context, session: Session | None = None):
    try:
        rows, checksum, pid = engine.submit(task, session, time_left=context.time_remaining)
    except TimeoutError:
        context.abort(grpc.StatusCode.DEADLINE_EXCEEDED, "Retry the saved request.")
    except ValueError as exc:
        context.abort(grpc.StatusCode.INVALID_ARGUMENT, str(exc))
    except PermissionError as exc:
        context.abort(grpc.StatusCode.PERMISSION_DENIED, str(exc))
    except RuntimeError as exc:
        context.abort(grpc.StatusCode.UNAVAILABLE, str(exc))
    except psycopg.errors.UndefinedColumn:
        context.abort(
            grpc.StatusCode.FAILED_PRECONDITION,
            "Stop the backend and run backend.database upgrade.",
        )
    except psycopg.Error:
        context.abort(grpc.StatusCode.UNAVAILABLE, "Database unavailable. Retry with the same ID.")
    return pb.Receipt(submission_id=task.key, row_count=rows, checksum=checksum, worker_pid=pid)
