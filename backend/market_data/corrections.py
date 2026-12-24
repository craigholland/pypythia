"""Snapshot only explicit operator approvals, never comparison feeds or candidate files."""

import csv
import hashlib
import json
import re
import stat
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from io import StringIO
from pathlib import Path
from urllib.parse import urlsplit

from backend.domain.errors import InvalidReview
from backend.domain.market_time import SOURCE_ZONE

_COLUMNS = (
    "pair source_sha256 csv_row raw_stamp raw_first raw_second reason "
    "context_file context_locator forexite_low_at_plus5 forexite_high_at_plus5 "
    "status verified_bid verified_ask verified_stamp_utc evidence_url evidence_locator reviewer"
).split()
_LIMIT = 16 * 1024**2


@dataclass(frozen=True, slots=True, repr=False)
class Correction:
    """One approved physical row. Keep timestamp overrides as absolute UTC instants."""

    pair: str
    source: str
    row: int
    original: tuple[str, str, str]
    prices: tuple[Decimal, Decimal] | None
    instant: datetime | None
    digest: str
    fields: tuple[str, ...]


def _check_evidence(record: dict[str, str]) -> None:
    """Validate the local citation without contacting its host."""
    for key in ("reason", "reviewer", "evidence_locator", "evidence_url"):
        if not record[key].strip() or not record[key].isprintable():
            raise InvalidReview
    url = record["evidence_url"]
    if "\\" in url or any(ch.isspace() for ch in url):
        raise InvalidReview
    parsed = urlsplit(url)
    if (
        parsed.scheme not in {"http", "https"}
        or not parsed.hostname
        or parsed.username is not None
        or parsed.netloc.endswith(":")
        or parsed.port == 0
    ):
        raise InvalidReview
    if ":" not in parsed.hostname:
        labels = parsed.hostname.removesuffix(".").split(".")
        if not all(re.fullmatch("[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label) for label in labels):
            raise InvalidReview


def _approved(record: dict[str, str], row: int) -> Correction:
    """Require canonical positive sides and/or a UTC instant in the original source month."""
    _check_evidence(record)
    left, right = record["verified_bid"], record["verified_ask"]
    prices = None
    if left or right:
        if not all(re.fullmatch(r"[0-9]+(?:\.[0-9]+)?", p) for p in (left, right)):
            raise InvalidReview
        prices = Decimal(left), Decimal(right)
        if not 0 < prices[0] <= prices[1]:
            raise InvalidReview
    original = (record["raw_stamp"], record["raw_first"], record["raw_second"])
    instant = None
    if stamp := record["verified_stamp_utc"]:
        if not re.fullmatch(
            r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{3})?Z", stamp
        ):
            raise InvalidReview
        instant = datetime.fromisoformat(stamp)
        # Reject impossible months now. The selected clock makes the exact
        # check once the reviewed development period is available.
        fixed = instant.astimezone(SOURCE_ZONE)
        if original[0][:6] not in (
            fixed.strftime("%Y%m"),
            (fixed + timedelta(hours=1)).strftime("%Y%m"),
        ):
            raise InvalidReview
    if prices is None and instant is None:
        raise InvalidReview
    digest = hashlib.sha256(json.dumps(record, sort_keys=True).encode()).hexdigest()
    return Correction(
        record["pair"],
        record["source_sha256"],
        row,
        original,
        prices,
        instant,
        digest,
        tuple(record.values()),
    )


def _decisions(records: Iterable[Sequence[str]]) -> tuple[Correction, ...]:
    """Use one validation path for both CSV inputs and supplied snapshots."""
    seen = set()
    approved = []
    for values in records:
        record = dict(zip(_COLUMNS, values, strict=True))
        pair, source, number = values[:3]
        if (
            not re.fullmatch("[A-Z]{6}", pair)
            or not re.fullmatch("[0-9a-f]{64}", source)
            or not re.fullmatch("[1-9][0-9]{0,9}", number)
            or not re.fullmatch("[0-9]{8} [0-9]{6}(?:[0-9]{3})?", record["raw_stamp"])
            or (source, number) in seen
        ):
            raise InvalidReview
        seen.add((source, number))
        if record["status"] == "approved":
            approved.append(_approved(record, int(number)))
        elif record["status"] not in ("unresolved", "provisional", "rejected"):
            raise InvalidReview
    return tuple(sorted(approved, key=lambda c: (c.source, c.row)))


def load_ledger(directory: Path) -> tuple[Correction, ...]:
    """Read a bounded operator-selected local ledger. Missing or redirected files fail closed."""
    path = directory / "price-review.csv"
    try:
        if directory.resolve() != directory.absolute() or path.is_symlink():
            raise InvalidReview
        info = path.lstat()
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT
        ):
            raise InvalidReview
        with path.open("rb") as f:
            raw = f.read(_LIMIT + 1)
        reader = csv.reader(StringIO(raw.decode("utf-8-sig"), newline=""), strict=True)
        if len(raw) > _LIMIT or next(reader, None) != _COLUMNS:
            raise InvalidReview
        return _decisions(reader)
    except OSError, ValueError, OverflowError, csv.Error:
        raise InvalidReview from None


def recheck(ledger: tuple[Correction, ...]) -> tuple[Correction, ...]:
    """Reconstruct the approved decisions before using a caller or worker snapshot."""
    try:
        checked = _decisions(c.fields for c in ledger)
    except AttributeError, TypeError, ValueError, OverflowError:
        raise InvalidReview from None
    if checked != ledger:
        raise InvalidReview
    return checked


def select(
    ledger: tuple[Correction, ...], pair: str, month: str, source: str
) -> tuple[Correction, ...]:
    """Require the source hash and logical month to agree in both directions."""
    result = []
    for change in ledger:
        target = change.pair == pair and change.original[0][:6] == month
        if target != (change.source == source):
            raise InvalidReview
        if target:
            result.append(change)
    return tuple(result)
