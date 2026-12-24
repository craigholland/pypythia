"""Bounded operator import of a reviewed, price-free source inventory."""

import re
from collections.abc import Sequence
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass
from pathlib import Path

from backend.adapters.market_calendar import load_fx_calendar
from backend.adapters.market_store import policy
from backend.domain.errors import InvalidReview
from backend.domain.market_access import ReadPolicy
from backend.domain.market_bars import Publication
from backend.domain.market_quotes import Quarantine
from backend.domain.market_time import SourceClock
from backend.market_data.corrections import (
    Correction,
    SideReview,
    load_ledger,
    load_sides,
    select,
    select_side,
)
from backend.market_data.exclusions import RangeReview, load_ranges, select_range
from backend.market_data.histdata import read_month
from backend.market_publication import (
    Absence,
    StagedMonth,
    _bounds,
    _build,
    commit_version,
    stage_ticks,
)


@dataclass(frozen=True)
class SurveyedMonth:
    """One inventoried source including the reviewed disposition of any rejected file."""

    month: str
    path: Path
    sha256: str
    rows: int
    exclusion: Absence | None = None


@dataclass(frozen=True)
class _Task:
    """One non-overlapping monthly write within the unpublished staging directory."""

    stage: Path
    plan: Publication
    source: SurveyedMonth | Absence
    begin: int
    first: int
    changes: tuple[Correction, ...]
    sides: tuple[SideReview, ...]
    ranges: tuple[RangeReview, ...]


def _schedule(
    stage: Path,
    plan: Publication,
    sources: Sequence[SurveyedMonth | Absence],
    clock: SourceClock,
    ledger: tuple[Correction, ...] = (),
    sides: tuple[SideReview, ...] = (),
    ranges: tuple[RangeReview, ...] = (),
) -> list[_Task]:
    """Check all names and reserve disjoint sequences before starting any writers."""
    tasks = []
    through = None
    first = 0
    for source in sources:
        start, end = _bounds(source.month, clock)
        if through is None:
            begin = start
        elif through != start:
            raise ValueError("Account for every source month exactly once in order")
        through = end
        digest = source.sha256 if isinstance(source, SurveyedMonth) else ""
        changes = select(ledger, plan.instrument, source.month, digest)
        layout = select_side(sides, plan.instrument, source.month, digest)
        block = select_range(ranges, plan.instrument, source.month, digest)
        if (changes or layout or block) and (
            isinstance(source, Absence)
            or source.exclusion
            or (changes and changes[-1].row > source.rows)
            or (layout and layout.rows != source.rows)
            or (
                block
                and (
                    block.rows != source.rows
                    or layout
                    or any(block.first <= c.row <= block.last for c in changes)
                )
            )
        ):
            raise InvalidReview
        tasks.append(
            _Task(
                stage,
                plan,
                source,
                begin,
                first,
                changes,
                (layout,) if layout else (),
                (block,) if block else (),
            )
        )
        if isinstance(source, Absence):
            if source.defect:
                raise ValueError("An excluded ZIP must be checked against its survey")
            continue
        name = f"HISTDATA_COM_ASCII_{plan.instrument}_T_{source.month}.zip"
        if (
            source.path.name.lower() != name.lower()
            or not source.path.is_absolute()
            or type(source.rows) is not int
            or source.rows <= 0
            or not re.fullmatch("[0-9a-f]{64}", source.sha256)
        ):
            raise ValueError("Invalid inventory entry")
        if source.exclusion is None:
            first += source.rows
        elif (
            source.exclusion.month != source.month
            or not source.exclusion.defect
            or source.exclusion.defect.source_sha256 != source.sha256
        ):
            raise ValueError("Exclusion must identify the same source")
    if not 0 < first <= 2**64:
        raise ValueError("Invalid total row count")
    return tasks


def _write(task: _Task) -> StagedMonth | Absence:
    """Recheck the original ZIP before writing ticks or reporting an approved exclusion."""
    source = task.source
    if isinstance(source, Absence):
        return source
    calendar = load_fx_calendar()
    clock = SourceClock(calendar.new_york, task.plan.periods[0])
    month = read_month(
        source.path,
        calendar,
        ledger=task.changes,
        sides=task.sides,
        ranges=task.ranges,
        clock=clock,
    )
    if isinstance(month, Quarantine):
        if month.reason == "correction-boundary":
            raise ValueError("Time correction crosses an access boundary")
        # The trusted caller must supply the separately reviewed finding and approval.
        # A new reason, different witness row or importer fault is still a blocker.
        approved = source.exclusion
        if (
            approved is None
            or month.source_rows != source.rows
            or approved.defect != month.confirm_vendor_defect(source.sha256)
        ):
            raise ValueError("Unexpected quarantine")
        return approved
    q = month.quality
    if (
        source.exclusion is not None
        or q.source_rows != source.rows
        or q.source_sha256 != source.sha256
        or q.month != source.month
        or q.instrument != task.plan.instrument
    ):
        raise ValueError("Archive does not match inventory")
    return stage_ticks(task.stage, task.plan, calendar, month, task.begin, task.first)


def _review_directory(
    pair: str, sources: Sequence[SurveyedMonth | Absence], explicit: Path | None
) -> Path | None:
    """Use the trusted operator inventory's conventional sibling, never the process CWD."""
    if explicit is not None:
        return explicit
    roots = {
        s.path.parent.parent
        for s in sources
        if isinstance(s, SurveyedMonth)
        and s.path.parent.name.upper() == pair
        and s.path.parent.parent.name.lower() == "histdata"
    }
    if not roots:
        return None
    if len(roots) != 1:
        raise InvalidReview
    (root,) = roots
    if any(isinstance(s, SurveyedMonth) and s.path.parent != root / pair for s in sources):
        raise InvalidReview
    directory = root / "patch"
    try:
        directory.lstat()
    except FileNotFoundError:
        return None
    except OSError:
        raise InvalidReview from None
    return directory


def _archive(
    stage: Path,
    plan: Publication,
    sources: Sequence[SurveyedMonth | Absence],
    workers: int,
    patch_dir: Path | None = None,
) -> bytes:
    """Consume bounded results in source order, irrespective of process completion order."""
    if type(workers) is not int or not 1 <= workers <= 24:
        raise ValueError("Expected one to 24 archive writers")
    directory = _review_directory(plan.instrument, sources, patch_dir)
    ledger = load_ledger(directory) if directory is not None else ()
    sides = load_sides(directory) if directory is not None else ()
    ranges = load_ranges(directory) if directory is not None else ()
    calendar = load_fx_calendar()
    clock = SourceClock(calendar.new_york, plan.periods[0])
    tasks = _schedule(stage, plan, sources, clock, ledger, sides, ranges)
    if workers == 1:
        raw = _build(stage, plan, calendar, map(_write, tasks), archive=True)
    else:
        with ProcessPoolExecutor(max_workers=min(workers, len(tasks))) as pool:
            parts = pool.map(_write, tasks, buffersize=workers * 2)
            raw = _build(stage, plan, calendar, parts, archive=True)
    if directory != _review_directory(plan.instrument, sources, patch_dir) or (
        directory is not None
        and (
            load_ledger(directory) != ledger
            or load_sides(directory) != sides
            or load_ranges(directory) != ranges
        )
    ):
        raise InvalidReview
    return raw


def publish_archive(
    plan: Publication,
    sources: Sequence[SurveyedMonth | Absence],
    *,
    workers: int = 1,
    patch_dir: Path | None = None,
) -> str:
    """Publish under the configured local policy, with no provider or diagnostic dependency."""
    approved = ReadPolicy(plan.revision, *plan.periods)

    def build(stage: Path) -> bytes:
        """Require the same local split before processing and before registration."""
        if policy() != approved:
            raise ValueError("Archive requires a matching approved split")
        raw = _archive(stage, plan, sources, workers, patch_dir)
        if policy() != approved:
            raise ValueError("Archive split changed during publication")
        return raw

    return commit_version(build)
