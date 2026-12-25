"""Read one HistData archive into a validated snapshot without extracting or publishing."""

import hashlib
import re
import zipfile
import zlib
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import Decimal
from io import BytesIO
from pathlib import Path

from backend.domain.errors import InvalidReview
from backend.domain.market_quotes import (
    AppliedCorrection,
    Coverage,
    Finding,
    Quality,
    Quarantine,
    Quote,
    SideOrder,
    SideSwitch,
    observation_gap,
)
from backend.domain.market_time import FxCalendar, ReplayCursor, SourceClock, Timeframe
from backend.market_data.corrections import Correction, SideReview, recheck, select, select_side
from backend.market_data.exclusions import RangeCheck, RangeReview, select_range

_ARCHIVE = re.compile(r"HISTDATA_COM_ASCII_([A-Z]{6})_T_([0-9]{6})\.zip", re.ASCII | re.I)
_STAMP = re.compile(rb"[0-9]{8} (?:[01][0-9]|2[0-3])[0-5][0-9][0-5][0-9](?:[0-9]{3})?")
_NUMBER = re.compile(rb"[+-]?(?:[0-9]+(?:\.[0-9]+)?|\.[0-9]+)")
_MAX_ZIP = 256 * 1024**2
_MAX_CSV = 512 * 1024**2
_MILLISECOND = timedelta(milliseconds=1)


def _line(raw: bytes) -> bytes:
    """Remove only an LF or CRLF terminator when comparing original rows."""
    return raw.removesuffix(b"\r\n") if raw.endswith(b"\r\n") else raw.removesuffix(b"\n")


def _fields(line: bytes) -> tuple[str, datetime, Decimal, Decimal, Decimal] | None:
    """Parse the strict headerless ASCII format without rounding or propagating input."""
    if len(line) > 256:
        return None
    stamp, *tokens = line.split(b",")
    if len(tokens) != 3 or not _STAMP.fullmatch(stamp):
        return None
    numbers = [token.strip(b" ") for token in tokens]
    if not all(_NUMBER.fullmatch(token) for token in numbers):
        return None
    raw = stamp.decode("ascii")
    try:
        wall = datetime.fromisoformat(raw[:15] + ("." + raw[15:] if raw[15:] else ""))
    except ValueError:
        return None
    first, second, volume = (Decimal(token.decode("ascii")) for token in numbers)
    return raw, wall, first, second, volume


@dataclass(frozen=True)
class Month:
    """A fully checked month backed by the exact immutable CSV bytes used for validation."""

    quality: Quality
    _csv: bytes = field(repr=False)
    _duplicate_offsets: frozenset[int] = field(repr=False)
    # Hold the original frozen evidence by reference. A modified copy must
    # go through validation again, even if the decoded price digest matches.
    _changes: tuple[Correction, ...] = field(repr=False)
    clock: SourceClock
    _validated: tuple[Quality, frozenset[int], tuple[Correction, ...], SourceClock] = field(
        repr=False
    )

    def verify_snapshot(self) -> None:
        """Require the original ZIP evidence, quality, duplicate locations and CSV bytes."""
        if (
            (self.quality, self._duplicate_offsets, self._changes, self.clock) != self._validated
            or hashlib.sha256(self._csv).hexdigest() != self.quality.csv_sha256
            or len(self._duplicate_offsets) != self.quality.coverage.identical_duplicates
        ):
            raise ValueError("Changed source snapshot")

    def rows(self, first_sequence: int) -> Iterator[Quote]:
        """Stream retained rows without reusing any excluded physical positions."""
        if (
            type(first_sequence) is not int
            or not 0 <= first_sequence <= 2**64 - self.quality.source_rows
        ):
            raise ValueError("Every source sequence must fit uint64")
        offset = 0
        changes = {c.row: c for c in self._changes}
        gap = self.quality.exclusion
        for number, line in enumerate(BytesIO(self._csv), start=1):
            if gap and gap.first_row <= number <= gap.last_row:
                offset += len(line)
                continue
            fields = _fields(_line(line))
            if fields is None:
                raise RuntimeError("Validated row failed to decode")
            stamp, wall, first, second, volume = fields
            digits = min(len(stamp) - 15, self.quality.fractional_digits)
            change = changes.get(number)
            effective = change.instant if change and change.instant else self.clock.instant(wall)
            position = ReplayCursor(effective, first_sequence + number - 1)
            bid, ask = self.quality.order.at(number).bid_ask(first, second)
            if change and change.prices:
                bid, ask = change.prices
            yield Quote(
                self.quality.source_sha256,
                number,
                stamp,
                digits,
                position,
                bid,
                ask,
                volume,
                offset in self._duplicate_offsets,
            )
            offset += len(line)


def _coverage(
    data: bytes,
    index: list[int],
    origin: datetime,
    calendar: FxCalendar,
    replacements: dict[int, tuple[Decimal, Decimal]],
    duplicates: set[int],
    order: SideOrder | SideSwitch,
    switch_offset: int,
    exclusion: RangeCheck | None,
) -> tuple[Coverage, frozenset[int]]:
    """Walk a separate chronological index so even nonadjacent ties count once."""
    index.sort()
    stream = BytesIO(data)
    gaps = []
    tied = extra = differing = outside = 0
    first = previous = origin + timedelta(milliseconds=index[0] // len(data))
    week = None
    start = 0
    while start < len(index):
        millis = index[start] // len(data)
        instant = origin + timedelta(milliseconds=millis)
        end = start + 1
        while end < len(index) and index[end] // len(data) == millis:
            end += 1
        if end - start > 1:
            tied += 1
            extra += end - start - 1
            lines = set()
            sides = set()
            for i in range(start, end):
                offset = index[i] % len(data)
                stream.seek(offset)
                line = _line(stream.readline())
                if line in lines:
                    duplicates.add(offset)
                    if not replacements:
                        continue
                lines.add(line)
                fields = _fields(line)
                if fields is None:
                    raise RuntimeError("Validated tie failed to decode")
                # The sorted tie index stores byte offsets, not row numbers.
                if isinstance(order, SideSwitch):
                    layout = order.before if offset < switch_offset else order.after
                else:
                    layout = order
                pair = layout.bid_ask(fields[2], fields[3])
                sides.add(replacements.get(offset, pair))
            differing += len(sides) > 1
        if week is None or instant >= week.end:
            week = calendar.interval(instant, Timeframe.WEEK)
        if week is None:
            outside += end - start
        if exclusion and previous < exclusion.intervals[0][0] <= instant:
            # No retained observation may cross the reviewed physical run.
            # Account independently for time before, between and after its labels.
            for left, right in exclusion.intervals:
                if previous < left and (gap := observation_gap(previous, left, calendar)):
                    gaps.append(gap)
                previous = right
        if previous < instant and (gap := observation_gap(previous, instant, calendar)):
            gaps.append(gap)
        previous = instant
        start = end
    return Coverage(
        first_utc=first,
        last_utc=previous,
        outside_session=outside,
        tied_groups=tied,
        repeated_timestamps=extra,
        identical_duplicates=len(duplicates),
        differing_price_groups=differing,
        gaps=tuple(gaps),
    ), frozenset(duplicates)


def _validate(
    data: bytes,
    instrument: str,
    month: str,
    source: str,
    calendar: FxCalendar,
    changes: tuple[Correction, ...],
    clock: SourceClock,
    review: SideReview | None,
    exclusion: RangeCheck | None,
) -> Month | Quarantine:
    """Require a uniform layout or validate the reviewed switch against every source row."""
    order: SideOrder | SideSwitch | None = review.order if review else None
    switch_offset = 0
    previous = None
    origin = None
    backward = digits = scale = offset = 0
    volume_available = False
    decoded = hashlib.sha256()
    index: list[int] = []
    pending = {c.row: c for c in changes}
    replacements = {}
    # Retain duplicate identity even if a time correction splits an original tie.
    moved = {c.original[0] for c in changes if c.instant}
    originals: set[bytes] = set()
    duplicates: set[int] = set()
    for number, raw in enumerate(BytesIO(data), start=1):
        parsed = _fields(_line(raw))
        if parsed is None:
            return Quarantine("malformed-row", source, number)
        stamp, wall, first, second, volume = parsed
        if stamp[:6] != month:
            return Quarantine("wrong-month", source, number)
        try:
            instant = clock.instant(wall)
        except ValueError:
            return Quarantine("source-clock", source, number, Finding.IMPORTER_DEFECT)
        if exclusion and exclusion.skip(number, stamp, instant, first, second, volume):
            offset += len(raw)
            continue
        if stamp in moved:
            key = _line(raw)
            if key in originals:
                duplicates.add(offset)
            originals.add(key)
        if wall.microsecond:
            digits = 3
        if review:
            if not clock.reviewed(instant):
                raise InvalidReview
            if number == review.order.switch_row - 1:
                if stamp != review.previous_stamp or first == second:
                    raise InvalidReview
            if number == review.order.switch_row:
                if stamp != review.switch_stamp or first == second:
                    raise InvalidReview
                switch_offset = offset
            # A separate price approval cannot hide contradictory source order.
            bid, ask = review.order.at(number).bid_ask(first, second)
            if bid > ask:
                raise InvalidReview
        effective_stamp = stamp
        change = pending.pop(number, None)
        if change:
            columns = raw.split(b",")
            if (
                stamp,
                columns[1].strip(b" ").decode(),
                columns[2].strip(b" ").decode(),
            ) != change.original:
                raise InvalidReview
            if change.instant:
                if clock.reviewed(instant) != clock.reviewed(change.instant):
                    return Quarantine(
                        "correction-boundary", source, number, Finding.IMPORTER_DEFECT
                    )
                instant = change.instant
                if exclusion:
                    exclusion.check_retained(number, instant)
                try:
                    corrected = clock.wall_at(instant)
                except ValueError:
                    raise InvalidReview from None
                if corrected.strftime("%Y%m") != month:
                    raise InvalidReview
                effective_stamp = corrected.isoformat()
            if change.prices:
                first, second = change.prices
                replacements[offset] = change.prices
        if first <= 0 or second <= 0 or volume < 0:
            return Quarantine("invalid-value", source, number)
        if not review and first != second and not (change and change.prices):
            observed = SideOrder.BID_FIRST if first < second else SideOrder.ASK_FIRST
            if order is not None and order != observed:
                return Quarantine("mixed-order", source, number)
            order = observed
        if previous is not None and instant < previous:
            backward += 1
        previous = instant
        scale = max(
            scale,
            len(format(first, "f").partition(".")[2]),
            len(format(second, "f").partition(".")[2]),
        )
        volume_available |= volume != 0
        decoded.update(
            f"{number},{effective_stamp},{first:f},{second:f},{volume:f}\n".encode("ascii")
        )
        # Signed elapsed UTC time handles both offset changes and out-of-order rows.
        if origin is None:
            origin = instant
        elapsed = (instant - origin) // _MILLISECOND
        index.append(elapsed * len(data) + offset)
        offset += len(raw)
    if review and (not switch_offset or len(index) != review.rows):
        raise InvalidReview
    gap = exclusion.finish(len(index)) if exclusion else None
    if pending or any(
        c.instant and c.instant.microsecond and (not digits or len(c.original[0]) == 15)
        for c in changes
    ):
        raise InvalidReview
    if origin is None:
        return Quarantine("empty", source)
    if order is None:
        return Quarantine("ambiguous-order", source)
    decoded.update(order.value.encode("ascii"))
    coverage, duplicate_offsets = _coverage(
        data, index, origin, calendar, replacements, duplicates, order, switch_offset, exclusion
    )
    quality = Quality(
        instrument=instrument,
        month=month,
        source_sha256=source,
        csv_sha256=hashlib.sha256(data).hexdigest(),
        decoded_sha256=decoded.hexdigest(),
        calendar=calendar.identity,
        availability=clock.rule,
        order=order,
        fractional_digits=digits,
        price_scale=scale,
        volume_available=volume_available,
        rows=len(index),
        timestamp_reversals=backward,
        coverage=coverage,
        exclusion=gap,
        corrections=tuple(
            AppliedCorrection(c.row, c.digest, c.prices is not None, c.instant is not None)
            for c in changes
        ),
    )
    return Month(
        quality,
        data,
        duplicate_offsets,
        changes,
        clock,
        (quality, duplicate_offsets, changes, clock),
    )


def _payload(archive: bytes, instrument: str, month: str) -> bytes | None:
    """Check the member identity, size and CRC without writing any extracted files."""
    expected = {f"{instrument}_{month}.CSV", f"DAT_ASCII_{instrument}_T_{month}.CSV"}
    with zipfile.ZipFile(BytesIO(archive)) as bundle:
        entries = bundle.infolist()
        if len(entries) not in (1, 2):
            return None
        data = None
        for item in entries:
            name = item.filename.upper()
            if item.orig_filename != item.filename or item.flag_bits & 1:
                return None
            if name in expected and data is None and item.file_size <= _MAX_CSV:
                data = bundle.read(item)
            elif re.fullmatch(r"[A-Z0-9_. -]+\.TXT", name) and item.file_size <= 1024**2:
                bundle.read(item)
            else:
                return None
        return data


def read_month(
    path: Path,
    calendar: FxCalendar,
    *,
    ledger: tuple[Correction, ...] = (),
    sides: tuple[SideReview, ...] = (),
    ranges: tuple[RangeReview, ...] = (),
    clock: SourceClock | None = None,
) -> Month | Quarantine:
    """Snapshot one file read-only and return either a whole month or a safe blocking result."""
    source = None
    try:
        if path.is_symlink() or not path.is_file():
            return Quarantine("unreadable-source")
        with path.open("rb") as handle:
            archive = handle.read(_MAX_ZIP + 1)
        if len(archive) > _MAX_ZIP:
            return Quarantine("archive-size")
        source = hashlib.sha256(archive).hexdigest()
        match = _ARCHIVE.fullmatch(path.name)
        if not match:
            return Quarantine("archive-name", source)
        instrument, month = match[1].upper(), match[2]
        try:
            data = _payload(archive, instrument, month)
        except zipfile.BadZipFile, NotImplementedError, EOFError, UnicodeError, zlib.error:
            return Quarantine("corrupt-or-unsupported", source)
        if data is None:
            return Quarantine("archive-layout", source)
    except OSError:
        return Quarantine("unreadable-source", source)
    except Exception:
        return Quarantine("archive-reader", source, finding=Finding.IMPORTER_DEFECT)
    try:
        changes = select(recheck(ledger), instrument, month, source)
        review = select_side(sides, instrument, month, source)
        decision = select_range(ranges, instrument, month, source)
        if decision and review:
            raise InvalidReview
        if clock is None:
            clock = SourceClock(calendar.new_york, None)
        if clock.new_york is not calendar.new_york:
            return Quarantine("source-clock", source, finding=Finding.IMPORTER_DEFECT)
        check = RangeCheck(decision, clock) if decision else None
        result = _validate(data, instrument, month, source, calendar, changes, clock, review, check)
        if isinstance(result, Quarantine):
            # Count all physical CSV records from the same verified bytes, including
            # rows after the first fault and a final row without a line terminator.
            rows = data.count(b"\n") + int(bool(data) and not data.endswith(b"\n"))
            return Quarantine(result.reason, source, result.row_number, result.finding, rows)
        return result
    except InvalidReview:
        return Quarantine("correction-review", source, finding=Finding.IMPORTER_DEFECT)
    except Exception:
        return Quarantine("decoder", source, finding=Finding.IMPORTER_DEFECT)
