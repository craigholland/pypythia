# Two-window replay rehearsal

Use the [rendering trial](chart-trial.md) to compare chart libraries. This
separate rehearsal measures the desktop path from a control action through
native IPC, authenticated reads, authorization, storage, reply validation
and the next two animation frame callbacks. The second callback gives the
browser an opportunity to paint. It cannot measure physical scanout.

## Run the synthetic workload

Use a clean Windows checkout after the [offline checks](../README.md#local-build-and-verification).
Keep their offline caches and PostgreSQL binaries available. Use fresh local
temporary directories and remove operator runtime, profile, provider and
PostgreSQL overrides. Keep package downloads disabled. No existing market
data, configured installation or backup drive is needed.

1. Run the short, hidden preflight below. It checks both WebViews, all three
   seek positions and seven measured steps. It substitutes a timer for the
   frame callbacks. Disregard its times.
2. On an unlocked interactive desktop with two usable monitors, reserve a
   quiet slot for the visible run. Pause builds and other trials. Repeat with
   `visible` in place of `preflight`. The debug test opens two maximized
   windows with focus disabled. Leave the windows unobstructed and allow
   them to close automatically. A test failure invalidates the timing run.

```powershell
$env:PYPYTHIA_LIVE = '1'
$env:PYPYTHIA_REPLAY_TRIAL = 'preflight'
try {
    .\.venv\Scripts\python.exe -m pytest -q -s tests/replay_trial.py
} finally {
    Remove-Item Env:PYPYTHIA_LIVE, Env:PYPYTHIA_REPLAY_TRIAL
}
```

The [driver](../tests/replay_trial.py) initializes disposable storage,
disconnects a simulated backup target, and publishes a synthetic monthly
ZIP. A synthetic checksum worker receives successive two-second jobs with
short handoffs. The driver samples authenticated platform health while
those jobs run. It checks successful receipts, the launch, dataset identity,
one desktop startup and an empty exposure ledger. Ordinary tests never
request visible windows.

## Fixed inputs

The read limit of 373 days prevents reproducing 96 weekly intervals in a
single request. Keep the original library comparison unchanged. Both
windows use one version, all six clocks, bid by default and a common
synthetic week starting Sunday 22:00 UTC. A one-second stream has one
missing five-minute interval. The last segment has two observations at each
even second. The [controls](../frontend/src-tauri/src/replay-trial.js)
check every step against the expected UTC instant and source position.

- **Cold** is the first six-chart Seek in each fresh WebView after catalog
  selection. It ends near hour 50, in an eight-hour range from 151,800 to
  180,600 seconds after the weekly open. The cursor starts at second
  179,939 with the maximum sequence. Startup and publication are outside
  the measurement. The operating system's file cache can already be warm.
- **Seek** repeats ten cycles of three one-hour windows centered at 3,600,
  90,000 and 180,000 seconds after the weekly open. Report all 30 seeks
  per window and the three positions separately.
- **Replay** restores the eight-hour range, steps ten times to warm up, then
  requests 100 further steps across a five-minute close. The first is due
  immediately, then every 100 ms. Each Step uses the same single-quote
  operation as Play. Wait for both callbacks before sending another input.
  Late steps remain in order, with no skipped quotes. Also record elapsed
  time and the count taking more than 100 ms.
- Change side before actions 6, 16, …, 96 (zero-based), cycling ask, spread,
  bid. Missing acknowledgment means any chart lacks the requested side.
  Late means the second callback arrived over 100 ms after the **scheduled**
  time, including accumulated delay. Neither count tests physical input.

## Record and compare

Keep raw logs local. Summarize each window's CSS viewport and scale, cold
load and median / p95 latencies in milliseconds. Use the mean of the middle
pair for an even-sized median and nearest rank for p95. The `TRIAL` output
includes action to second callback (`to_frames`), native read (`read`) and
the portion after the shared DOM commit (`after_commit`). The last excludes
synchronous chart work during commit. Percentiles of different parts are
independent and cannot be subtracted as paired timings.

Also record missed and late actions, completed jobs, health call latency
(one request then a 250 ms wait), and the sum of private MiB for the desktop
and its WebView descendants just after warm-up and after replay. The two
memory samples establish neither peak usage nor a long-term leak.

For the release check, independently verify the published version and manifest
first. Select representative approved development weeks with room for the
whole contributing intervals. Repeat the same window sizes, clocks, relative
offsets, seeks, warm-up, 100 ordered steps and side changes. Check actual
positions against independently decoded eligible observations instead of
the synthetic sequence formula. Record density, ties, known gaps and any
workload differences privately. The synthetic driver accepts no real source
path. Keep the real check separate. A missed agreed limit blocks release.

## Approved 0.4.0 limits

Score each visible window separately for each development slice. Keep the
two windows running together throughout the measured workload. Record
the three seek positions separately and score all 30 seeks together.

| Metric | Limit |
| --- | --- |
| Cold six-chart read | At most 1,000 ms |
| Seek and replay, each | Median at most 300 ms and p95 at most 500 ms |
| Ordered replay | At least 3 steps per second per window |
| Missed inputs or skipped quotes | Zero |
| Authenticated health across the run | p95 at most 250 ms |
| Combined private memory growth after warm-up | At most 128 MiB |

Divide 100 by elapsed replay seconds to measure sustained speed. Report
lateness against the scheduled 10 Hz cadence separately. Keep every
attempt and explain any invalid run before repeating it.

When investigating a slow read, separate catalog lookup, advancing to the
next eligible quote, completed bars and developing candles. Check equal
timestamps and reversed source order. Repeat with a range starting inside
an hour and spanning a session boundary. Compare all six clocks against
the unfiltered tick reference, including spreads, gaps and availability.
