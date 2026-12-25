"""Print only a price-free monthly report. Never start a runtime or write a dataset."""

import json
import sys
from dataclasses import asdict
from pathlib import Path

from backend.adapters.market_calendar import load_fx_calendar
from backend.domain.exposure import Period
from backend.domain.market_quotes import Finding, Quarantine
from backend.domain.market_time import SourceClock
from backend.market_data.corrections import load_ledger, load_sides
from backend.market_data.exclusions import load_ranges
from backend.market_data.histdata import read_month


def main(args: list[str]) -> int:
    """Keep paths, source bytes, row values and internal exceptions out of both streams."""
    development = None
    if len(args) >= 4 and args[-3] == "--development-us":
        try:
            development = Period(int(args[-2]), int(args[-1]))
        except ValueError:
            return 2
        args = args[:-3]
    if len(args) != 1 and not (len(args) == 3 and args[1] == "--patch-dir"):
        print(
            "Usage: python -m tools.inspect_month SYNTHETIC_ZIP [--patch-dir DIRECTORY] "
            "[--development-us START END]",
            file=sys.stderr,
        )
        return 2
    try:
        ledger = load_ledger(Path(args[2])) if len(args) == 3 else ()
        sides = load_sides(Path(args[2])) if len(args) == 3 else ()
        ranges = load_ranges(Path(args[2])) if len(args) == 3 else ()
        calendar = load_fx_calendar()
        clock = SourceClock(calendar.new_york, development)
        result = read_month(
            Path(args[0]), calendar, ledger=ledger, sides=sides, ranges=ranges, clock=clock
        )
        if isinstance(result, Quarantine):
            print(json.dumps(asdict(result), sort_keys=True))
            return 1
        report = asdict(result.quality)
        for entry, gap in zip(
            report["coverage"]["gaps"], result.quality.coverage.gaps, strict=True
        ):
            entry["unexplained"] = gap.unexplained
        print(json.dumps(report, sort_keys=True, default=str))
        return 0
    except Exception:
        print(json.dumps({"finding": Finding.IMPORTER_DEFECT, "reason": "inspection"}))
        return 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
