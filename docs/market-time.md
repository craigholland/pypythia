# FX sessions and replay visibility

The importer, publisher and chart reader need to agree on three questions.
Which interval contains a quote? When could the reader know it? Which earlier
rows share its timestamp? The [monthly importer](histdata.md) applies the
source clock and coverage rules below. The existing synthetic diagnostic path
is unchanged.

## Source and replay clocks

Keep the original timestamp text, file identity, row number and actual
precision alongside the converted instant. A source stamp has no zone suffix.

- New archive publications use `histdata-development-ny-v2`. Interpret
  development stamps in `America/New_York` using the same pinned IANA data
  as the session calendar. Local noon maps to 17:00 UTC in January and
  16:00 UTC in July. Use the historical rule for the exact instant,
  including the different US transition dates before 2007. Quarantine
  nonexistent and ambiguous labels. The importer cannot choose a fold.
- Determine eligibility from the original fixed UTC−05:00 interpretation
  and the approved half-open development interval. The converted instant
  must also be inside that interval. Keep all later periods at UTC−05:00,
  including a label at the exclusive cutoff. A time correction supplies
  an absolute UTC instant. Check the original and corrected instants against
  the same access assignment and enforce the source month in its own clock.
- Existing versions and synthetic fixtures using `histdata-recorded-time-v1`
  retain UTC−05:00 year-round. Readers use the recorded UTC positions and
  the version's own rule. Changing a source clock requires a new version.

Both rules make a quote available at its recorded instant.
A whole-second value gives no evidence of the exact fraction or
delivery time. Preserve that uncertainty. Do not add artificial milliseconds.
Changing this assumption requires a new dataset version.

Within an instrument and version, assign a stable source sequence in manifest
file order and original row order. Preserve every row, including byte-identical
duplicates. Neither parallel parsing nor a new Parquet row group changes that
sequence. A replay cursor is the inclusive pair (UTC availability, sequence).
Compare the time first and the sequence only on ties. For example, a cursor on
row 41 includes row 40 at the same instant, but never row 42. A cutoff at a
later instant includes all three. Normalize aware instants to `datetime.UTC`
at the boundary before calling the domain model.

## Session calendar

The calendar adapter loads America/New_York from the locked tzdata wheel.
Record the returned calendar identity and availability rule in the version
manifest. The calendar identity includes the IANA revision. A change to either
the session rule or its zone data requires a new version. A missing zone is an
error. The workstation's local zone is irrelevant.

Intervals include the left endpoint and exclude the right. A tick at an end
belongs to the following open interval. All boundaries below are New York
wall times. Store the resolved instants in UTC.

| Clock | Interval |
| --- | --- |
| 1W | Sunday 17:00 through Friday 17:00, excluding the close |
| 1D | One 17:00 opening through the next 17:00, Sunday through Thursday starts |
| 4H | Six intervals starting at 17:00, 21:00, 01:00, 05:00, 09:00 and 13:00 |
| 1H, 15m, 5m | Consecutive intervals of the named length from the daily opening |

The regular weekend has no trading interval. Keep and flag any source rows
outside the session for quality review. Never silently move them into a bar.
A Friday close and the following Sunday open can have different UTC offsets.
No holiday closures are inferred from missing quotes. Never fabricate candles
or treat a missing interval as evidence that a market was scheduled to close.

## Developing and completed bars

Use only eligible quotes in the event-time interval whose replay positions
are at or before the cursor. At the declared price scale, the first and last
values give open and close, and the extrema give high and low. Calculate these
four values independently for bid, ask and the spread of each quote
(`ask - bid`). Subtracting independent highs would combine different quotes.

A stored bar can be served as final only at or after its exclusive end **and**
when the cursor reaches its readiness position. Readiness is the latest of
all contributing availability positions and any delayed delivery of the
completed bar. A nominal close alone cannot authorize the final values.
Until then, build the developing view from eligible ticks. Future changes
cannot alter earlier prices, gap flags, bounds, scaling or coverage. Full
quality reports belong to inspection, outside cursor-driven computation.

## Read contract

The backend market-data module resolves the requested immutable version and
checks every contributing range before reading any file or cache entry. It
serves one bounded snapshot of up to six clocks per window. A continuation
is valid only for the same version, instrument, clocks, range, cursor and
policy revision. Reject conflicting continuations and discard superseded
replies. Research workers do not serve charts.

A permitted development read requires no permanent access event or backup
disk. Refusals and openings retain their own durable evidence. A request
crossing a protected boundary cannot use a precomputed bar to bypass access
checks. No protected prices are available to the desktop or CLI.
