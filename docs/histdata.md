# Inspect a synthetic HistData month

Use the locked Python environment from the [setup guide](../README.md).
Run from the repository root with a synthetic ZIP outside the checkout.
Keep the archive and report local.

```powershell
.\.venv\Scripts\python.exe -m tools.inspect_month $syntheticZip
.\.venv\Scripts\python.exe -m pytest -q tests/test_histdata.py
```

The command reads one file without extracting it or starting a runtime.
It prints a price-free JSON report and exits with 0 on success, 1 for
quarantine or 2 for incorrect usage. It writes no dataset. A successful
inspection grants no permission to import other sources.

## Input and validation

Use `HISTDATA_COM_ASCII_PAIR_T_YYYYMM.zip`, where `PAIR` stands for six
ASCII letters. Supply one matching `PAIR_YYYYMM.csv` or
`DAT_ASCII_PAIR_T_YYYYMM.csv` at the archive root. One optional plain
`.txt` member is allowed. The reader checks member CRCs. The current
in-memory limits are 256 MiB compressed, 512 MiB for the CSV, 1 MiB for
the note and 256 bytes per record excluding the line ending. Budget for a
separate chronological index during validation. Release each month before
processing the next.

Each headerless ASCII row contains a timestamp, two positive decimal sides
and nonnegative volume, separated by commas. Use LF or CRLF. Timestamps
are `YYYYMMDD HHMMSS` or `YYYYMMDD HHMMSSfff` in the named source month.
A UTC instant can fall in the following month. Keep the original stamp.
Report whole seconds when all fractions are zero and millisecond precision
when any fraction is nonzero. Bare seconds retain zero fractional digits.

The first unequal pair establishes the file order. Every other unequal
pair must agree. Equal sides are valid in either order. All-equal,
mixed-order, malformed and empty files block the entire handoff. No
row-level price swap, timestamp repair, exclusion or gap fill occurs.

## Handoff to publication

Call `backend.market_data.histdata.read_month(path, calendar)` with the
[locked calendar](market-time.md) from `load_fx_calendar()`. A `Quarantine`
carries a safe reason, archive digest when available and offending row
when known. After CSV validation fails, `source_rows` counts all records
from the same bytes, including those beyond the fault. A rejected archive
without a countable CSV cannot establish a surveyed row count.
Keep unresolved inputs separate from unexpected importer
failures. Only after independent source confirmation may a reviewer call
`confirm_vendor_defect(reviewed_sha256)` for those exact bytes. All three
outcomes block publication. A confirmed defect still requires a separate
Owner decision about exclusion.

A successful `Month` retains the checked bytes. Use `month.quality` for
the manifest and `month.rows(first_sequence)` for immutable observations.
Assign contiguous uint64 positions in manifest file order, increasing the
next starting sequence by `quality.rows`. Rows retain the archive SHA-256,
one-based source row, raw time, precision, inclusive UTC replay position,
exact decimal bid and ask, source volume and exact duplicate flag. Source
volume is unavailable for analysis when `volume_available` is false.
The observed price scale is the maximum number of decimal places on either
side. Preserve trailing zeroes. Check any conversion to a declared dataset
scale for exactness and range before publishing.

The ZIP and CSV digests cover the original bytes. To reproduce the ordered
decoded SHA-256 for `histdata-month-v1`, append one ASCII line per row in
source order, including duplicates. Join one-based row number, raw stamp,
first and second decimal in **source column order**, and volume with commas.
Use fixed-point decimal formatting preserving scale, then one LF. Finally
append `bid-first` or `ask-first` without a newline. File compression, line
endings and manifest sequence offsets have no effect on this digest.

## Interpreting coverage

- Count adjacent backward steps in source order. Replay uses availability
  first and sequence only on ties. A later source row can belong to the
  preceding trading day.
- Group all observations at the same instant, even nonadjacent rows.
  `tied_groups` counts groups with multiple rows. `repeated_timestamps`
  counts rows beyond the first per group. `identical_duplicates` counts
  repeats of the same record bytes excluding line endings.
  `differing_price_groups` counts groups with different numeric sides.
  One group can have both duplicates and differing quotes.
- Coverage bounds are the earliest and latest instants. Count every row
  outside the session. Report consecutive distinct instants more than five
  minutes apart. Split elapsed time into scheduled weekend closure and open
  time. Flag more than five minutes of open time as unexplained. Do not
  infer holiday closures. Use `quality.gap_to(next_quality, calendar)` for
  consecutive files of the same instrument, including missing months.
- These are whole-file inspection results. Recompute counts within the
  permitted slice for bounded inspection. Never use the full report to
  populate replay, predict the end of a gap or scale a chart.

The [publisher](market-publication.md) consumes validated months in source
order. Keep every source row, including exact duplicates.
