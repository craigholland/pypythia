# Six-chart rendering trial

**Selected for [Markets](market-client.md)** — Lightweight Charts 5.4.0
used less CPU and had lower update times on both screens.
Apache ECharts 6.1.0 used less private memory at the end of both runs.
Both met this short replay workload. The application bundles only the selected
library and its required dependency. Its charts disable the logo. Settings →
About → Third-party notices includes the credit, link and license texts.

## Results

Each row describes one maximized WebView2 window with six charts. A and B
were the two largest displays, with client viewports of 2560 × 1370 CSS
pixels at 150% and 2560 × 1369 at 100% respectively. Dual rows ran together.
Times in milliseconds are median / p95 across 100 updates per window.

| Library | Windows | View | Update | Two frame callbacks | Missed / late actions |
| --- | --- | --- | ---: | ---: | ---: |
| Lightweight Charts | One | A | 1.00 / 1.60 | 9.95 / 18.00 | 0 / 0 |
| ECharts | One | A | 8.55 / 10.80 | 24.10 / 33.30 | 0 / 0 |
| ECharts | Two | A | 9.90 / 13.70 | 27.75 / 33.20 | 0 / 0 |
| ECharts | Two | B | 9.60 / 13.60 | 25.90 / 33.30 | 0 / 0 |
| Lightweight Charts | Two | A | 0.90 / 1.50 | 12.00 / 16.80 | 0 / 0 |
| Lightweight Charts | Two | B | 0.90 / 1.30 | 11.70 / 16.70 | 0 / 0 |

CPU and memory cover the trial host and its WebView2 descendants together.
CPU is the change in user plus kernel seconds divided by wall seconds
(one fully busy logical processor is 1.0). Memory is summed private bytes
at the post-warm-up barrier and after the last result, in MiB.

| Library | Windows | Mean CPU cores | Start → end | Change |
| --- | --- | ---: | ---: | ---: |
| Lightweight Charts | One | 0.129 | 305.5 → 895.6 | +590.1 |
| ECharts | One | 0.231 | 317.6 → 474.8 | +157.2 |
| ECharts | Two | 0.421 | 574.4 → 715.2 | +140.8 |
| Lightweight Charts | Two | 0.124 | 782.0 → 1113.5 | +331.5 |

These are four short runs on one Windows 11 workstation, once per
configuration in table order. The two-window Lightweight Charts run used
slightly less CPU than its single-window run. Treat that difference as
noise. Initialization, deferred drawing, caching and garbage collection
can shift the endpoints substantially. They establish neither peak memory
nor a steady-state leak. Include a longer memory soak before accepting a
production budget.

## Method and limits

- The [fixture](../tools/chart_trial/fixture.py) uses the [session calendar](market-time.md)
  and one synthetic EUR/USD version. Its compact rendering projection is
  206,736 UTF-8 bytes, SHA-256
  `9757b19c470e16bdb758b2847c04d463ed34203fe1f8cfcfd8dcfefefbdaf3bf`.
  Each of 1W, 1D, 4H, 1H, 15m and 5m starts with 96 historical slots.
  One known five-minute hole has a blank slot and a dashed marker. There
  is no interpolated price. The replay includes a five-minute close.
- One inclusive UTC microsecond and sequence cursor advances all six
  panels per window. Tied quotes retain distinct decimal-string sequences
  above the JavaScript safe integer limit. The fixture computes each
  spread before aggregation. The [adapters](../tools/chart_trial/trial.js)
  plot checked integer units, display five decimal places and verify the
  libraries' different candle field orders. The hidden check reads back
  the last candle at every step and checks gap placement. This covers
  the synthetic price range only.
- After ten warm-up frames each view schedules 100 changes at 10 Hz.
  Both libraries replace the forming bar and append on rollover.
  Lightweight Charts uses series updates. ECharts receives the revised
  bounded array through `setOption`. Each adapter rebuilds the side on
  a selector change. Animation is off. Each view finished in about ten
  seconds. The first change is due immediately.
- Update time covers synchronous application and chart calls for all six
  panels. Drawing can be deferred. The second timing includes two animation
  frame callbacks after dispatch, a paint opportunity with refresh-phase
  noise. Neither timing measures display scanout. The median averages the
  middle two samples and p95 uses nearest rank.
- Every tenth update, starting at six, clicks the next bid/ask/spread
  button programmatically. A missed action lacks a handler acknowledgment.
  A late action exceeds 100 ms from its scheduled time through the second
  callback. These ten actions per window do not test physical input.
- The trial does no RPC, storage, playback scheduling across processes or
  live market reads. After selection, measure synthetic end-to-end cold
  load, seek and replay through paint, memory growth and diagnostic
  response under load. Agree numeric limits with the Owner before a
  full-archive development trial. These measurements set no acceptance limit.

## Redistribution and offline use

Both libraries use [Apache 2.0](https://www.apache.org/licenses/LICENSE-2.0).
For distribution include the license, preserve applicable notices, identify
changed files and carry the bundled components' required notices.

- [TradingView 5.4.0](https://github.com/tradingview/lightweight-charts/tree/v5.4.0)
  provides a [standalone build](https://tradingview.github.io/lightweight-charts/docs).
  Its [attribution guidance](https://github.com/tradingview/lightweight-charts/blob/v5.4.0/README.md#license)
  calls for the [NOTICE](https://github.com/tradingview/lightweight-charts/blob/v5.4.0/NOTICE)
  credit and a visible TradingView link. The trial shows these in the footer
  and prevents navigation. Include the upstream notice even though this
  tarball contains only the license file. Retain the [fancy-canvas MIT notice](https://github.com/tradingview/fancy-canvas/blob/master/LICENSE)
  and account for the README's 0BSD tslib credit.
- [Apache ECharts 6.1.0](https://github.com/apache/echarts/tree/6.1.0)
  supports a [local script](https://echarts.apache.org/handbook/en/get-started/).
  Keep the [NOTICE](https://github.com/apache/echarts/blob/6.1.0/NOTICE)
  and packaged LICENSE including its [d3 BSD terms](https://github.com/apache/echarts/blob/6.1.0/licenses/LICENSE-d3).
  Include [zrender's BSD notice](https://github.com/ecomfe/zrender/blob/6.1.0/LICENSE)
  and [tslib terms](https://github.com/microsoft/tslib/blob/2.3.0/LICENSE.txt).

The trial reads a verified local bundle into a disposable HTML page.
No installation, CDN, network data or telemetry is required. The page's
content security policy denies network access. Navigation is restricted
to the trial file, and the harness rejects policy violations or resource
loads. This observation concerns the tested page, not unrelated browser
or OS services.

## Reproduce

Use the normal [Windows build](../README.md#local-build-and-verification),
a fresh temporary directory outside Git and the two original npm tarballs
in a separate approved folder. Supply these locally. The runner checks the
archive SHA-256 values in [run.py](../tools/chart_trial/run.py) before
reading the standalone member. They were checked against the SHA-512
integrity declarations for [lightweight-charts 5.4.0](https://registry.npmjs.org/lightweight-charts/5.4.0)
and [echarts 6.1.0](https://registry.npmjs.org/echarts/6.1.0).

```powershell
pwsh -NoProfile -File .\tools\check.ps1 -Offline
cargo build --locked --offline -p pythia-desktop --example chart_trial
$python = '.\.venv\Scripts\python.exe'
foreach ($lib in 'lightweight','echarts') {
    & $python -m tools.chart_trial.run $archives $lib hidden
}
```

Hidden mode validates both paths without timing or visible windows.
For the visible run, reserve both large displays and pause competing builds.
Use the same display scale and viewport for each candidate. Each command
creates a fresh profile and closes its own windows. Leave them unobscured.

```powershell
& $python -m tools.chart_trial.run $archives lightweight single
& $python -m tools.chart_trial.run $archives echarts single
& $python -m tools.chart_trial.run $archives echarts dual
& $python -m tools.chart_trial.run $archives lightweight dual
```

Match dual results by viewport and scale, since completion order can vary.
Keep profiles, archives and raw output outside the repository.
