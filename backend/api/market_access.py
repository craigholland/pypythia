"""Translate authenticated bar and quality requests at the shared native RPC boundary."""

from dataclasses import replace

import grpc

from backend.adapters.rpc import authenticate, require_metadata
from backend.domain.errors import StaleRead, UnknownDataset
from backend.domain.exposure import Period
from backend.domain.market_access import Selection
from backend.domain.market_time import Timeframe
from backend.research_engine.market_access import MarketAccess
from pythia_api.v1 import market_pb2 as pb

_CLOCKS = {
    pb.WEEK_1: Timeframe.WEEK,
    pb.DAY_1: Timeframe.DAY,
    pb.HOUR_4: Timeframe.FOUR_HOURS,
    pb.HOUR_1: Timeframe.HOUR,
    pb.MINUTE_15: Timeframe.FIFTEEN_MINUTES,
    pb.MINUTE_5: Timeframe.FIVE_MINUTES,
}


def _selection(request) -> Selection:
    """Require explicit numeric presence, including a zero cursor or endpoint."""
    bars = isinstance(request, pb.ReadBarsRequest)
    query = request.query if bars else request
    span = query.range
    if (
        not span.HasField("start_utc_us")
        or not span.HasField("end_utc_us")
        or len(request.page.continuation) > 256
    ):
        raise ValueError
    cursor = None
    if bars:
        if not query.cursor.HasField("available_utc_us") or not query.cursor.HasField(
            "source_sequence"
        ):
            raise ValueError
        cursor = (query.cursor.available_utc_us, query.cursor.source_sequence)
    return Selection(
        request.page.request_id,
        query.key.version,
        query.key.instrument,
        query.policy_revision,
        Period(span.start_utc_us, span.end_utc_us),
        request.page.limit,
        tuple(_CLOCKS[c] for c in query.timeframes) if bars else (),
        cursor,
        query.advance_one_quote if bars else False,
    )


def guarded_page(access: MarketAccess, request, context, fetch, *, supporting_ranges=None):
    """Bind every page to authenticated launch and hide rejection details from both clients."""
    authenticate(context)
    require_metadata(
        context, "x-pythia-launch", access.launch.encode(), grpc.StatusCode.FAILED_PRECONDITION
    )
    try:
        selection = _selection(request)
        if supporting_ranges is not None:
            selection = replace(selection, support=tuple(supporting_ranges(selection)))
    except ValueError, KeyError:
        context.abort(grpc.StatusCode.INVALID_ARGUMENT, "Invalid market request")
    try:
        return access.read(selection, request.page.continuation, fetch)
    except StaleRead:
        context.abort(grpc.StatusCode.FAILED_PRECONDITION, "Market snapshot expired")
    except UnknownDataset:
        context.abort(grpc.StatusCode.NOT_FOUND, "Market version unavailable")
    except Exception:
        context.abort(grpc.StatusCode.PERMISSION_DENIED, "Market read refused")
