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

To reproduce the [archive clock](market-time.md#source-and-replay-clocks)
on a synthetic file, supply the development period's inclusive start and
exclusive end in UTC Unix microseconds. Put these arguments last, after
any review directory. Without them, inspection keeps the legacy fixed offset.

```powershell
.\.venv\Scripts\python.exe -m tools.inspect_month $syntheticZip --development-us $startUs $endUs
```

In Python, pass `clock=SourceClock(calendar.new_york, plan.periods[0])`
to `read_month` with the same loaded calendar. Inspection always reads a
whole ZIP. The clock option does not limit what is decoded or grant access
to a file that spans restricted dates.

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

By default the first unequal pair without a price correction establishes
the file order. Every other uncorrected unequal pair must agree. Equal
sides are valid in either order. All-equal, unreviewed mixed-order,
malformed and empty files block the entire handoff. No automatic price
sorting, timestamp repair, exclusion or gap fill occurs.

## Approved interior exclusions

An unresolved file stays in quarantine. Only the operator may record a
specific Owner-approved exclusion for a verified source defect. Use the
optional UTF-8 file `range-exclusions.csv` in the trusted patch directory,
alongside a valid `price-review.csv` (header only if there are no row reviews).

```text
pair,source_sha256,source_rows,first_row,last_row,first_stamp,last_stamp,reason,status,evidence_sha256,approval_ref
```

Use one record per original ZIP and pair-month. Identify the uppercase pair,
lowercase ZIP SHA-256, original physical count, inclusive one-based first
and last rows, and exact raw labels at both endpoints. Keep the supporting
evidence privately and verify its SHA-256 before import. Supply that digest
and a printable private reference to the approval. Only `approved` activates
the record. The other review statuses grant no exclusion.

The physical block must be strictly inside the file, within development
and ordered by nondecreasing label. Every CSV row must still decode.
No side switch for this ZIP or correction inside the block may coexist
with this decision. Retained raw and corrected times must stay on their
respective sides of the block. Validate the remaining quotes normally,
including their common column order.

- `minute-precision-mixed-order` requires positive quotes, both column
  directions and whole-minute labels. Report one half-open UTC interval
  from the first minute through the end of the last minute.
- `nonpositive-second-labels` requires two distinct whole-second endpoint
  labels. Every affected row must match one of them exactly and both price
  fields must be zero or negative. Repeated rows still need separate
  physical positions. Report each UTC second as its own half-open interval.
  A valid price field, a third label, a fractional second or a negative
  volume blocks this decision. Never substitute a nearby observation.

The monthly report records these intervals once in `quality.exclusion`.
Apply the ordinary gap threshold separately before, between and after
them. Time between isolated seconds has no exclusion approval. A coverage
boundary does not imply an observed quote.
Retain the immutable ZIP and separate supporting evidence.
For whole-file synthetic inspection use both `--patch-dir` and
`--development-us`. Python callers pass `ranges=load_ranges(directory)`
from `backend.market_data.exclusions` alongside the other reviews and clock.

## Reviewed column order

For a development ZIP with one verified change in column order, the
operator can add `side-order-review.csv` alongside `price-review.csv` in
the trusted patch directory. Use UTF-8 with this header in order.

```text
pair,source_sha256,source_rows,switch_row,previous_stamp,switch_stamp,before,after,status,evidence_sha256,reviewer
```

Record one decision per ZIP and pair-month. Use the uppercase pair,
lowercase ZIP SHA-256, total physical rows and **first one-based row of
the second layout**. Copy the raw timestamp of the immediately preceding
row and of the switch row. Timestamps may tie or reverse. Set the two
layouts to `ask-first` and `bid-first` in the observed order. The first
layout runs from row one through the row preceding the switch. The
second covers every remaining row.

Only `approved` activates a decision. Supply the lowercase SHA-256 of the
private supporting evidence and a printable reviewer. Keep the evidence
for independent verification. The importer records its digest and never
follows external references. A missing file or an inactive decision
(`provisional`, `rejected` or `unresolved`) grants no change.

For whole-file synthetic inspection, pass both `--patch-dir` and
`--development-us`. In Python pass `sides=load_sides(directory)` alongside
the clock and row ledger. The archive publisher supplies these automatically.
Every original instant must lie in development. Both boundary rows must
have unequal sides. Every row must agree with its declared layout before
any separate price correction. A mismatch blocks the file. Equal quotes
away from the boundary, duplicate rows and original decimals are retained.

## Reviewed corrections

The archive operator can use a private, trusted `patch/price-review.csv`.
For a standalone inspection, supply the directory explicitly. An isolated
ZIP has no authority to select its own review ledger.

```powershell
.\.venv\Scripts\python.exe -m tools.inspect_month $syntheticZip --patch-dir $reviewDirectory
```

Use UTF-8 CSV with this header in order. Only this file can provide
individual replacements. The importer never follows a reference or a URL.

```text
pair,source_sha256,csv_row,raw_stamp,raw_first,raw_second,reason,context_file,context_locator,forexite_low_at_plus5,forexite_high_at_plus5,status,verified_bid,verified_ask,verified_stamp_utc,evidence_url,evidence_locator,reviewer
```

- Only the operator records an Owner-approved decision as `approved`.
  A printable reviewer, reason, HTTP(S) evidence URL and locator must identify
  evidence for that exact observation. Access to write this file is
  trusted. The importer validates the record locally. It accepts an ASCII
  hostname or IP address without embedded credentials.
  `unresolved`, `provisional` and `rejected` entries have no effect.
- Identify the six-letter pair, original lowercase ZIP SHA-256, one-based
  CSV row, exact source timestamp and both original price strings in
  file order, trimming only surrounding ASCII spaces. Keep one entry per
  ZIP digest and row. Identical observations need separate decisions.
- Supply a complete pair of positive decimal prices in bid, ask order
  with bid at most ask, an effective UTC timestamp, or both. A time must
  use `YYYY-MM-DDTHH:MM:SS[.fff]Z`, fit the source precision and stay
  within its source month and assigned evaluation period. The publisher
  checks the full split. An explicit UTC correction preserves its instant
  even during the repeated hour. Volume, raw
  time, original duplicate identity and sequence remain unchanged.
- Never substitute outside minute extrema, a same-second observation,
  a proposed order, or an unmatched list for approval. Unknown statuses,
  duplicate identities, stale decisions and missing required fields
  block the operation. Normal quarantine rules still apply to the
  resulting month. Repairing one row grants no exclusion for another.

In Python, use `load_ledger(directory)` from
`backend.market_data.corrections` and pass the snapshot as `ledger=`
to `read_month`. Keep an immutable copy of the reviewed ledger for retries.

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
Reserve uint64 positions in manifest file order, increasing the next
starting sequence by `quality.source_rows`. An approved interior exclusion
leaves its positions unused. `quality.rows` counts retained observations.
Rows retain the archive SHA-256,
one-based source row, raw time, precision, inclusive UTC replay position,
exact decimal bid and ask, source volume and exact duplicate flag. Source
volume is unavailable for analysis when `volume_available` is false.
The observed price scale is the maximum number of decimal places on either
side. Preserve trailing zeroes. Check any conversion to a declared dataset
scale for exactness and range before publishing.

The ZIP and CSV digests cover the original bytes. To reproduce the ordered
decoded SHA-256 for `histdata-month-v1`, append one ASCII line per row in
source order for retained observations, including duplicates. Join the
original one-based row number, raw stamp,
first and second decimal in **source column order**, and volume with commas.
Use fixed-point decimal formatting preserving scale, then one LF. Finally
append `bid-first` or `ask-first` without a newline. File compression, line
endings and manifest sequence offsets have no effect on this digest.

For a reviewed switch, append the two layouts and their first rows
instead, for example `ask-first@1,bid-first@4`. The quality report's
`order` field then contains `before`, `after`, `switch_row`, the evidence
digest and the digest of the approved record computed as below. A uniform
month retains the single order string and the original digest format.

For approved prices the decoded line uses verified bid then ask. For
approved times it uses the effective source wall time in Python ISO
format. The manifest retains each applied row number, which fields
changed, and the SHA-256 of the complete approved CSV record encoded
with Python's `json.dumps(record, sort_keys=True)` in UTF-8.
Original ZIP and CSV hashes still cover the unchanged bytes.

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
order. Preserve every original row. Only explicitly approved exclusions
may leave positions unused in the research stream.
