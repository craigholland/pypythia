"""Reduce a verified Arrow batch to the exact source rows needed for replay."""

from collections.abc import Iterator

import numpy as np
import pyarrow as pa

from backend.domain.errors import ReadDenied
from backend.domain.exposure import Period
from backend.domain.market_access import Position
from backend.domain.market_replay import Contribution

_FIVE_MINUTES = 300_000_000
_HOUR = 12 * _FIVE_MINUTES


def contributions(
    batch: pa.RecordBatch, span: Period, visible: Period, cursor: Position
) -> Iterator[Contribution]:
    """Retain both endpoints and every side and simultaneous spread extremum.

    All supported FX clocks and session boundaries fall on the UTC five-minute
    grid for modern New York offsets. Split again at the requested edges so gap
    evidence is exact even for a partial bucket. Fall back to individual points
    before the Unix epoch, without assuming historical alignment.
    """
    if any(column.null_count for column in batch.columns):
        raise ReadDenied
    at, seq, bid, ask = (
        batch.column(name).to_numpy() for name in ("available_us", "source_sequence", "bid", "ask")
    )
    t, n = cursor
    eligible = (at >= span.start_us) & (at < span.end_us) & ((at < t) | ((at == t) & (seq <= n)))
    indices = np.flatnonzero(eligible)
    if not indices.size:
        return
    indices = indices[np.lexsort((seq[indices], at[indices]))]
    times = at[indices]
    inside = (times >= visible.start_us) & (times < visible.end_us)
    bucket = times // _FIVE_MINUTES
    # Before the first visible UTC hour, no five- or fifteen-minute candle
    # intersects the request. All longer FX clocks and session edges fall on
    # whole hours for post-epoch New York. Keep the full first hour at 5m.
    earlier = (times >= 0) & (times < visible.start_us // _HOUR * _HOUR)
    bucket[earlier] = bucket[earlier] // 12 * 12
    cuts = np.flatnonzero((bucket[1:] != bucket[:-1]) | (inside[1:] != inside[:-1])) + 1
    start = 0
    for end in [*cuts.tolist(), len(indices)]:
        group = indices[start:end]
        start = end
        if len(group) > 8 and at[group[0]] >= 0:
            left, right = bid[group], ask[group]
            choices = {0, len(group) - 1}
            for values in (left, right, right - left):
                choices.update((int(values.argmin()), int(values.argmax())))
            keep = group[sorted(choices)]
        else:
            keep = group
        # Only endpoint order and extrema matter inside a bucket. Account for
        # all omitted interior rows exactly once, including identical duplicates.
        count = len(group) - len(keep) + 1
        for row in keep:
            yield Contribution((int(at[row]), int(seq[row])), int(bid[row]), int(ask[row]), count)
            count = 1
