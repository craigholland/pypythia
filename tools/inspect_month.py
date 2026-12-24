"""Print only a price-free monthly report. Never start a runtime or write a dataset."""

import json
import sys
from dataclasses import asdict
from pathlib import Path

from backend.adapters.market_calendar import load_fx_calendar
from backend.domain.market_quotes import Finding, Quarantine
from backend.market_data.corrections import load_ledger
from backend.market_data.histdata import read_month


def main(args: list[str]) -> int:
    """Keep paths, source bytes, row values and internal exceptions out of both streams."""
    if len(args) != 1 and not (len(args) == 3 and args[1] == "--patch-dir"):
        print(
            "Usage: python -m tools.inspect_month SYNTHETIC_ZIP [--patch-dir DIRECTORY]",
            file=sys.stderr,
        )
        return 2
    try:
        ledger = load_ledger(Path(args[2])) if len(args) == 3 else ()
        result = read_month(Path(args[0]), load_fx_calendar(), ledger=ledger)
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
