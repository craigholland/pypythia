"""Translate authenticated platform calls and native diagnostic outcomes to v1."""

import os
import re
from collections.abc import Callable
from typing import TYPE_CHECKING

import grpc

if TYPE_CHECKING:
    from backend.adapters.provider import Session
from backend.adapters.rpc import MAJOR, authenticate, require_metadata
from backend.domain.capacity import Capacity
from backend.domain.diagnostic import Diagnostic, Grant
from backend.domain.errors import (
    CommitUncertain,
    CursorAhead,
    Draining,
    HistoryUnavailable,
    StorageFailure,
    UpgradeRequired,
)
from backend.domain.history import Cursor, EventPage
from backend.domain.telemetry import Telemetry
from backend.research_engine.contracts import EventHistory
from backend.research_engine.engine import Engine
from pythia_api.v1 import platform_pb2 as pb
from pythia_api.v1 import platform_pb2_grpc as api


def validate_event_request(request: pb.RuntimeEventRequest) -> None:
    """Reject malformed v1 page bounds before consulting the event journal.

    Raises:
        ValueError: The requested size or explicit cursor is invalid. A well-formed
            older generation must reach the journal for gap reconciliation.
    """
    if not 1 <= request.limit <= 256:
        raise ValueError("Expected an event limit from 1 to 256")
    if request.HasField("after") and not re.fullmatch("[0-9a-f]{32}", request.after.generation):
        raise ValueError("Invalid event cursor generation")


def _catalog(current: Capacity) -> pb.WorkerCatalog:
    """Project every registration without disclosing process commands or credentials."""
    issues = {item.kind: item for item in current.recovery}
    catalog = pb.WorkerCatalog()
    for spec in current.workers:
        entry = catalog.types.add(
            requirements=pb.WorkerRequirement(
                worker_type=spec.key,
                cpu_slots=1,
                memory_mib=spec.memory_mib,
                gpu_slots=int(spec.gpu),
                vram_mib=spec.vram_mib,
            ),
            owner=pb.WorkerType.OWNER_PROVIDER if spec.provider else pb.WorkerType.OWNER_BUILTIN,
            label=spec.label,
            accepts_input_ref=spec.accepts_input_ref,
            available=spec.key in current.available,
        )
        if issue := issues.get(spec.key):
            entry.recovery.reason = issue.reason
            entry.recovery.retry_after_seconds = issue.seconds
    return catalog


def _resources(latest: Telemetry, launch: str) -> pb.ResourceTelemetry:
    """Publish only this launch's readings, preserving absence and measured zeros."""
    result = pb.ResourceTelemetry()
    if latest.launch == launch:
        for source, target in (
            (latest.machine, result.machine),
            (latest.job, result.job),
            (latest.gpu, result.gpu),
        ):
            if source is not None:
                target.observed_at_unix_ms = source.observed_at_unix_ms
                if source.utilization_percent is not None:
                    target.utilization_percent = source.utilization_percent
                if source.memory_used_bytes is not None:
                    target.memory_used_bytes = source.memory_used_bytes
                if source.memory_limit_bytes is not None:
                    target.memory_limit_bytes = source.memory_limit_bytes
    return result


def _page(page: EventPage) -> pb.RuntimeEventPage:
    """Encode validated transitions and preserve the exclusive resume position."""
    result = pb.RuntimeEventPage(
        next=pb.RuntimeCursor(generation=page.next.generation, sequence=page.next.sequence),
        has_more=page.has_more,
        gap=pb.RuntimeEventPage.Gap.Value("GAP_" + (page.gap or "none").upper()),
    )
    for sequence, item in page.events:
        component, severity = item.CODES[item.kind]
        result.events.add(
            sequence=sequence,
            event_id=item.event_id,
            occurred_at_unix_ms=item.occurred_at_unix_ms,
            launch=item.launch,
            component=component,
            severity=pb.RuntimeEvent.Severity.Value("SEVERITY_" + severity.upper()),
            kind=pb.RuntimeEvent.Kind.Value("KIND_" + item.kind.upper()),
            worker_type=item.worker_type,
        )
    return result


class Platform(api.PlatformServicer):
    """Serve client operations for one authenticated backend launch."""

    def __init__(
        self,
        engine: Engine,
        *,
        resources: Callable[[], Telemetry] | None = None,
        history: EventHistory | None = None,
        markets: bool = False,
    ):
        """Bind the shared application service without starting executors."""
        self.engine = engine
        self.resources = resources
        self.history = history
        self.markets = markets

    def health(self):
        """Combine native status with this process's launch and contract metadata."""
        state = self.engine.status()
        current = state.capacity
        launch = os.environ["PYPYTHIA_LAUNCH"]
        feed = self.history.status() if self.history else None
        return pb.Health(
            event_feed=pb.RuntimeFeedStatus(
                available=feed.available, history_incomplete=feed.history_incomplete
            )
            if feed
            else None,
            launch=launch,
            contract_major=MAJOR,
            backend_pid=os.getpid(),
            supervisor_pid=int(os.environ["PYPYTHIA_SUPERVISOR"]),
            cpu_pids=current.cpu_pids,
            gpu_pid=current.gpu_pid,
            gpu_enabled=current.gpu_enabled,
            worker_recovery=[
                pb.WorkerRecovery(
                    worker_type=item.kind,
                    reason=item.reason,
                    retry_after_seconds=item.seconds,
                    available=item.available,
                )
                for item in current.recovery
                if item.kind in {"cpu", "gpu"}
            ],
            gpu_configured=current.gpu_configured,
            provider_enabled=current.provider_enabled,
            provider_ready=bool(current.features),
            provider_status=current.provider_status,
            features=["diagnostic", "market_snapshot_v1"] if self.markets else ["diagnostic"],
            worker_catalog=_catalog(current),
            resources=_resources(self.resources(), launch) if self.resources else None,
            dataset=state.dataset,
            database_ready=state.database_ready,
        )

    def GetHealth(self, request, context):
        """Return the launch clients must bind to subsequent calls."""
        authenticate(context)
        return self.health()

    def check_launch(self, context):
        """Deny stale or ambiguous launch headers even with a valid client credential."""
        authenticate(context)
        require_metadata(
            context,
            "x-pythia-launch",
            os.environ["PYPYTHIA_LAUNCH"].encode(),
            grpc.StatusCode.FAILED_PRECONDITION,
            "Backend changed. Refresh status.",
        )

    def GetRuntimeEvents(self, request: pb.RuntimeEventRequest, context):
        """Authenticate before disclosing cursor validity, availability or retained events."""
        self.check_launch(context)
        if self.history is None:
            return context.abort(grpc.StatusCode.UNIMPLEMENTED, "Runtime events unsupported")
        try:
            validate_event_request(request)
            after = (
                Cursor(request.after.generation, request.after.sequence)
                if request.HasField("after")
                else None
            )
            return _page(self.history.read(request.limit, after))
        except CursorAhead:
            return context.abort(grpc.StatusCode.OUT_OF_RANGE, "Cursor ahead of history")
        except ValueError:
            return context.abort(grpc.StatusCode.INVALID_ARGUMENT, "Invalid runtime event request")
        except HistoryUnavailable:
            return context.abort(grpc.StatusCode.UNAVAILABLE, "History unavailable or incomplete")

    def SetGpu(self, request, context):
        """Apply authenticated GPU intent and return refreshed health."""
        self.check_launch(context)
        try:
            self.engine.set_gpu(request.enabled)
        except Draining as exc:
            context.abort(grpc.StatusCode.UNAVAILABLE, str(exc))
        except ValueError as exc:
            context.abort(grpc.StatusCode.FAILED_PRECONDITION, str(exc))
        return self.health()

    def SubmitDiagnostic(self, request, context):
        """Submit or replay the client's immutable named request."""
        self.check_launch(context)
        task = Diagnostic(request.submission_id, request.dataset, request.executor)
        return _respond(self.engine, task, context)

    def GetReceipt(self, request, context):
        """Read an existing client receipt only. Report NOT_FOUND without submitting."""
        self.check_launch(context)
        task = Diagnostic(request.submission_id, request.dataset, request.executor)
        return _respond(self.engine, task, context, read_only=True)


class Gateway(api.ProviderGatewayServicer):
    """Only the negotiated provider may call this service."""

    def __init__(self, engine: Engine, active: Callable[[], Session | None]):
        """Obtain current credentials per call so replacements revoke prior authority."""
        self.engine = engine
        self.active = active

    def SubmitDiagnostic(self, request, context):
        """Authenticate the instance and pass only its grant and opaque inputs inward."""
        session = self.active()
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
        return _respond(self.engine, task, context, session.grant)


def _respond(
    engine: Engine, task: Diagnostic, context, grant: Grant | None = None, *, read_only=False
):
    """Translate application failures without revealing credentials or driver diagnostics."""
    try:
        if read_only:
            result = engine.receipt(task)
        else:
            result = engine.submit(task, grant, time_left=context.time_remaining)
    except TimeoutError:
        return context.abort(grpc.StatusCode.DEADLINE_EXCEEDED, "Retry the saved request.")
    except ValueError as exc:
        return context.abort(grpc.StatusCode.INVALID_ARGUMENT, str(exc))
    except PermissionError as exc:
        return context.abort(grpc.StatusCode.PERMISSION_DENIED, str(exc))
    except UpgradeRequired:
        return context.abort(
            grpc.StatusCode.FAILED_PRECONDITION,
            "Stop the backend and run backend.database upgrade.",
        )
    except CommitUncertain:
        return context.abort(
            grpc.StatusCode.UNAVAILABLE, "Commit uncertain. Retry the saved request."
        )
    except StorageFailure:
        return context.abort(
            grpc.StatusCode.UNAVAILABLE, "Database unavailable. Retry with the same ID."
        )
    except RuntimeError as exc:
        return context.abort(grpc.StatusCode.UNAVAILABLE, str(exc))
    if result is None:
        return context.abort(grpc.StatusCode.NOT_FOUND, "No committed receipt for this request.")
    return pb.Receipt(
        submission_id=task.key,
        row_count=result.rows,
        checksum=result.checksum,
        worker_pid=result.pid,
    )
