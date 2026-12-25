# PyPythia

PyPythia is a local Windows research application. This development build exercises the
runtime with a fixed dataset of 65,536 integers. The desktop and CLI connect to the same
backend. You can run the entire CPU path from this checkout alone.

An optional [market reader](docs/market-reader.md) serves authorized synthetic
market snapshots on that same backend. Use Overview for version and quality
inspection and Markets to [seek, step or play](docs/market-client.md#replay-in-markets)
one or six charts per window. The [market client guide](docs/market-client.md)
also describes the matching read-only CLI commands. The operator archive
import remains separate.

## Local build and verification

Use a short local path, Windows 11 x64, PowerShell 7.4+, CPython 3.15 x64, uv, Node 24
with npm, stable Rust MSVC with rustfmt and Clippy, Visual Studio C++ Build Tools,
a Windows SDK and WebView2. The toolchains tested locally include Python 3.15.1,
uv 0.10.10 and Rust 1.93.0. Use a shell with no active virtual environment.

```powershell
pwsh -NoProfile -File .\tools\check.ps1
```

This installs locked CPU dependencies in `.venv`, verifies the contract package,
checks types and formatting, builds the Vite bundle and both Rust clients, and runs
the CPU tests without live services. Cargo generates its Rust bindings from the
verified schemas. Python uses the installed `pythia_api.v1` modules directly.
After UI edits, run `npm --prefix frontend run build` before
`cargo build --workspace --locked`. Development executables refer to this checkout.
Rebuild after moving it.

Run this check locally on the committed revision before opening or updating a
pull request. Use a clean checkout for review. Include the commit, command,
result and any skipped suites in the PR. A nonzero exit means the check failed.
Repeat after changes. There is no hosted build or upload.

The first build can download dependencies. Once the uv, npm and Cargo caches
are warm, add `-Offline` to require cached dependencies. A cache miss fails
the run. Use the standard command to populate the caches after lockfile changes.

For automatic verification on a trusted Windows checkout, run
`git -c core.hooksPath=.githooks push` for one push. The optional pre-push
hook checks a clean branch tip and stops the push on failure. To enable it
for every push in this clone, first check for existing hooks and then use
`git config --local core.hooksPath .githooks`. Undo with
`git config --local --unset core.hooksPath`. Never run unreviewed code
from outside contributors on a machine holding sensitive data.

### Shared contract package

The [1.1.0 release](https://github.com/craigholland/pypythia-grpc/releases/tag/1.1.0)
supplies all four v1 schemas, three synthetic fixtures and the Python bindings.
The annotated tag resolves to `833f6d3c927588ddff0ade8a2f3ba8940ec114d1`.
The wheel `pypythia_grpc-1.1.0-py3-none-any.whl` has SHA-256
`d37d2a3e0be1bed9184d114f7ced17e5a30bca4955dd71583cb8986e977bd63a`.
The application installs the `grpc` extra from the pinned public URL. It needs
no sibling repository or Python protocol compiler.

The [market client guide](docs/market-client.md) covers the typed catalog,
quality and synchronized bar reads. A backend without this optional service
leaves market data unavailable. Startup, health, events and diagnostics
continue independently.

The [offline chart comparison](docs/chart-trial.md) is a separate synthetic
experiment. Neither candidate is required to build or run PyPythia.

The first check in a clean checkout installs the release using `uv.lock`.
For a clean offline retest, use a second fresh clone with the same caches and
run `pwsh -NoProfile -File .\tools\check.ps1 -Offline`. For a package-only
check in a prepared shell, run these commands from the checkout root.

```powershell
uv sync --locked --offline --python 3.15 --no-python-downloads --link-mode copy
.\.venv\Scripts\python.exe -I -B tools\contracts.py --prepare
```

`tools/contract-release.json` records the reviewed wheel digest and SHA-256
of every file under its `pythia_api/` directory. The verifier checks the
pin and installed bytes without importing those modules. It creates the
ignored `contracts/` tree only when absent. The shared Rust client build and
the frontend test and build commands check the same files before use.
Run the verifier without `--prepare` for a read-only comparison.

When upgrading an older checkout, move any locally generated `pythia_api/`
aside. Preserve any edits before moving a stale `contracts/` directory aside.
Rerun the check to recreate it. If installed files differ, rebuild the
affected environment from a trusted cache or the verified release. Never
change the expected hashes to match an unexplained difference.

## Run a local diagnostic

Use a native PostgreSQL 17 binary distribution with its matching `bin`, `lib` and
`share` directories. Development was tested with 17.12. Set `PYPYTHIA_PGBIN` to
the binary directory. Use a new local NTFS home outside Git and your regular
Windows account. Initialization generates credentials, chooses loopback ports,
starts a new cluster and activates the first synthetic Parquet version.

```powershell
$env:PYPYTHIA_PGBIN = 'C:\tools\pgsql\bin'
Remove-Item Env:PYPYTHIA_RUNTIME -ErrorAction SilentlyContinue
$env:PYPYTHIA_HOME = Join-Path $env:LOCALAPPDATA 'PyPythia\dev-01'
$env:ENABLE_PYTHIA_CORE = 'false'
$python = '.\.venv\Scripts\python.exe'
$cli = '.\target\debug\pythia.exe'
& $python -m backend.database init
& $cli status
& $cli start
& $cli diagnose sample cpu
& $cli diagnose sample cpu
& $cli receipt sample
Start-Process -FilePath .\target\debug\pythia-desktop.exe
```

All three calls return the same receipt with checksum `2147450880`. A request name
binds the dataset and executor. To retry after a client failure, reuse that name
and executor. Choose a new name for new work. The Rust client saves the UUID and
request on NTFS before sending it. Both clients take the version for a new name
from authenticated health. PostgreSQL commits the receipt before the reply.
If commit acknowledgement is lost, check for a receipt before retrying.

Use **Get receipt** or `receipt NAME` to read a result by request name alone.
The shared Rust client authenticates `Platform.GetReceipt` with the current
launch and supplies the saved UUID, dataset and executor. The worker selection
only affects **Run check**. Lookup works during worker cooldown, after GPU
release or provider loss, and after a dataset change. It never creates a
request or dispatches work. A missing local request, missing commit
(`NOT_FOUND`), changed launch or unsupported backend produces an error.
Refresh status after a launch change. To explicitly retry uncommitted work,
use **Run check** or `diagnose NAME EXECUTOR` with the original inputs.

A new desktop profile opens on Research Overview. Open **Runtime Diagnostics** there,
from Settings or from the bottom status bar to manage the backend, run a
worker check or retrieve a receipt. Navigation retains each section in the
current window. Press **F11** to hide the title bar, status bar and optional
panels in that window. Press **F11** again or choose **Exit focus** to return.
Markets needs a published dataset and explicit development approval.
Regions marked **Under Development** have no research actions yet.

Use **Displays**, also available in Settings, to add Research windows and
move them between connected displays. The primary window owns these controls.
An asterisk marks unsaved changes to the arrangement. Closing a secondary
removes it from the current arrangement. Closing the primary closes the whole
desktop, with Save, Discard or Cancel when the arrangement has changed.
Navigation and the selected Markets timeframe resume automatically. **Save
Layout** records the current sections as the new starting point. **Restore
Saved Layout** clears navigation and selection overrides. Confirm **Restore
Defaults** to replace the layout with one Overview window. Both actions keep
preferences and notification read history.

PyPythia matches saved windows to active monitors. Windows can still list a
disconnected monitor on the same adapter. PyPythia skips those inactive entries.
If the primary window's display is missing, it shares an available display
with the existing secondary window when both fit. Temporary placement keeps
the saved assignments. Reconnect the monitor to restore them. Use **Refresh
displays** if Windows is slow to report the change.

The primary **Notifications** bell and **Settings → Notifications** show
the same in-app history. A count indicates unread events. An exclamation
mark indicates a history warning. Open the panel for the affected component,
severity, impact and UTC time. **Runtime Diagnostics** takes you directly
to the controls. Opening the bell never starts a backend or marks an event
read. **Mark shown as read** applies to the displayed list at the time of
the click. Later arrivals and events behind **Show earlier events** remain
unread. See [Notification delivery](docs/desktop-profile.md#notification-delivery)
for gaps, offline confirmations and recovery.

**Settings → Date & Time** previews clock, date, week start and optional local
time. **Apply** commits preferences, **OK** commits and closes, and **Cancel**
drops pending preferences. Layout actions take effect independently. No preference
restarts the backend. See [Desktop profile and recovery](docs/desktop-profile.md).

One native monitor makes the initial `open` decision per desktop instance.
Each view subscribes to its latest observation. The monitor waits four seconds
between probes, skips checks during user actions and reconnects through
read-only `status` after a failure. A user action supersedes older observations.
The native bridge returns diagnostic results only to the requesting view and
sends row counts and checksums as decimal strings so the view can show exact
integers. The CLI retains numeric JSON fields.

After a restart, retrying a saved name uses the new launch identity with the
original UUID, version and executor. An exact committed match returns the saved
receipt even if another version is active. Changed inputs are rejected. A request
without a receipt requires its original version to be active.

Simultaneous calls with the same UUID and inputs share one result. Each caller
has its own deadline. A different submission that needs a busy worker type
gets `UNAVAILABLE` when all workers of that type are occupied. Nothing is
queued. Retry with the same saved name when a worker is free. You can still
check health during computation.

The first desktop launch can start the backend. Both the desktop and CLI start
the supervisor without opening a Terminal window. Closing either client leaves
supervision active while Windows is awake and you remain signed in, including
while the workstation is locked. Check `Logs/backend.log` for startup output.
`status` only reads state. `restart` replaces the backend.
An explicit `stop` persists across desktop launches. PostgreSQL has
an independent lifetime. To finish a session, close the UI and run

```powershell
& $cli stop
& $python -m backend.database stop
```

On subsequent sessions restore the same environment, start PostgreSQL with
`& $python -m backend.database start` and run `& $cli start`. A failed startup
may require repair and `& $cli reset` before starting. Check `State/state.json`
and the backend, per-process JSONL and PostgreSQL logs in `Logs`. Keep the entire
runtime directory confidential. RPC uses loopback TLS with separate bearer tokens.
Any process with your Windows identity is within the trust boundary. The supervisor renews the
14-day loopback certificate automatically, including after extended downtime.
See [certificate renewal and recovery](docs/loopback-renewal.md) for how this
affects in-flight requests, saved results and explicit stops.

### Storage locations

With only `PYPYTHIA_HOME` set, the three roots below are siblings under that
directory. Each root must be new, outside Git and separate from the others.
Initialization checks all three before creating them. A flat 0.1.0 home needs
its original software. Use a fresh home for this build or follow the
[synthetic 0.3.0 migration rehearsal](docs/migrations.md).

| Default root | Contents |
| --- | --- |
| `Runtime` | `Config/settings.json`, `Config/active.json`, `Credentials`, `State`, `Requests` and `Logs` |
| `PostgreSQL` | One native cluster in `Data` |
| `Datasets` | Temporary files in `Staging`, immutable versions in `Published` and their records in `Manifests` |

For custom locations, use this alternative initialization in a fresh session
with the same Python and PostgreSQL binaries. Set `PYPYTHIA_RUNTIME` directly
to choose the runtime directory. Each omitted storage option defaults to the
corresponding sibling of that directory.

```powershell
Remove-Item Env:PYPYTHIA_HOME -ErrorAction SilentlyContinue
$base = Join-Path $env:LOCALAPPDATA 'PyPythia\dev-02'
$env:PYPYTHIA_RUNTIME = Join-Path $base 'control'
$pg = Join-Path $base 'database\cluster'
$sets = Join-Path $base 'research\versions'
& $python -m backend.database init --postgresql $pg --datasets $sets
```

On every restart, restore exactly one absolute locator, `PYPYTHIA_HOME` or
`PYPYTHIA_RUNTIME`. The clients and backend find `Config/settings.json` under
the runtime root. Its `roots` object records the resolved runtime, PostgreSQL
and dataset paths. The initialization options need no repetition. TLS files,
tokens and passwords in `Credentials` are restricted to the current user and
SYSTEM. Keep the runtime with its cluster. Removing it loses credentials and
saved requests even though the other two roots survive.

### Publish and activate a synthetic version

Start with the running example above. Publishing writes a fresh fixture of
65,536 consecutive integers starting at the requested offset. It checks the
staged rows, publishes a read-only `Published/<version>/sample.parquet` and
records the version, relative path and SHA-256 checksum in
`Manifests/<version>.json`. The checksum identifies the version. Repeating
a publication cannot overwrite an existing version.

A publisher holds an exclusive, delete-on-close Windows file in Staging for
that version. A competing publisher can retry after the handle closes. If
publication stops before the manifest appears, rerun the same publish command.
It resumes an empty directory or a lone matching file after verification.
An existing manifest always blocks republication. Leave unexpected files or
links in place for inspection. The active version changes only on activation.

**Synthetic Parquet v1**

This schema names the format. The SHA-256 digest identifies the exact file
bytes separately. Publishers and workers verify the digest, then decode those
same bytes. Require exactly one signed Int64 column named `x` and 65,536 rows
in file order. Required and optional Parquet fields are both compatible with
v1. No value may be null. Row `i` (zero-based) equals `offset + i` with a
starting offset in `0..2147483647`. Reject extra columns, casts, omissions,
duplicates and reordering before computation. The original manifest format
and existing valid versions remain unchanged.

```powershell
$a = (& $cli status | ConvertFrom-Json).dataset
$b = & $python -m backend.database publish --offset 1
if ($LASTEXITCODE) { throw 'Publication failed' }
& $python -m backend.database activate $b
if ($LASTEXITCODE) { throw 'Activation failed' }
& $cli restart
& $cli diagnose sample cpu
& $cli diagnose next cpu
```

Publishing leaves the selection unchanged. Activation verifies the manifest
and file before atomically replacing `Config/active.json`. The change applies
on the next backend start. Until then, even a replacement worker uses the
launch's original version and absolute read path. The host supplies both over
the worker's private initialization pipe. Each worker verifies the bytes
before decoding them.

After restart, `sample` returns the original receipt with checksum `2147450880`.
The new request `next` runs on B and returns `2147516416`. To switch back, use
`& $python -m backend.database activate $a` and restart the backend again.

### Existing development databases

The first move from a disposable 0.3.0 installation uses three separate
roots and a new application login. Follow the
[staging, rollback and cutover procedure](docs/migrations.md). Later
compatible changes use numbered in-place upgrades with the backend stopped.
Publication and activation require a current, available database. Keep
[provider receipt ownership](docs/providers.md#identity-upgrade-and-rollback)
intact across both paths.

Schema step 3 adds permanent refusal and opening records. See the
[exposure runbook](docs/exposure.md) for independent storage enrollment,
outage handling and the restore checkpoint. Ordinary development access
does not need a second disk.

For a stopped synthetic installation, follow the [backup and restore
runbook](docs/backup.md). It covers verified full copies, an independent
exposure stream, recovery into empty roots and an opt-in two-disk test.

### Backend memory

With the backend stopped, edit `Config/settings.json` under the runtime root. The optional
`job_memory_limit_gib` setting accepts a JSON integer from 1 through 1024.
Omitting it keeps the 4 GiB default. For example, add `"job_memory_limit_gib": 6`
for 6 GiB. At startup, check `backend.log` for the limit Windows reports in
bytes alongside the backend PID and launch ID.

The Windows Job Object caps total committed host memory across the backend and
all children in the job. Allow room for each CPU worker as you increase
`workers` and for the host memory of any GPU worker. GPU device memory is
separate. PostgreSQL and the detached supervisor run outside the job.
Per-workload limits are outside the scope of this build.

### Runtime history

The supervisor and backend append confirmed transitions to
`State/events.sqlite3` under the protected runtime root. Stop and failure
status include a `transition` with the same ID, UTC milliseconds (decimal
string), launch and kind as the journal. An unreachable backend alone cannot
confirm a stop.

Use `pythia events` to read up to 64 retained events, or pass
`events LIMIT [GENERATION SEQUENCE]` with a limit from 1 through 256.
For the next page supply the exact `next.generation` and `next.sequence`
strings from the prior page. Keep your previous position on errors. Check
`gap` and `history_incomplete` even on an empty page. See the
[v1 replay rules](docs/runtime-v1.md#event-delivery) for expiry and journal
replacement. Neither `events` nor `status` starts or repairs a runtime.

History expires after 90 days on startup and hourly while running, including
idle periods. Each process queues up to 256 pending observations. A writer
waits up to 25 ms per SQLite lock attempt, tries at most three times and has
250 ms to drain on shutdown. The next launch or repair
reconciles the latest supervisor confirmation and up to 32 unacknowledged
predecessors by ID. Overflow leaves an independent warning. Expiry can leave
a hole between retained sequences when two producers commit out of time
order. Cursors before that hole see an expiry gap without losing earlier
retained events. A lost worker event cannot be
reconstructed from a later health sample.

If `status` shows `history_incomplete: true`, consult the local runtime logs.
A failed read can trigger a temporary warning. A writer that detects a
potential loss also leaves a sticky warning in `State/history-incomplete`
independently of SQLite. Once contention clears, retry from the same cursor. A lifecycle
`reset` preserves the journal, cursor and generation. Neither retention nor
repair changes research records or committed receipts.

For confirmed SQLite corruption only, stop the runtime and verify `stopped`.
From the configured backend environment run
`python -m backend.lifecycle replace-journal`. The command requires both locks,
refuses healthy or unconfirmed storage and refuses SQLite sidecars. Preserve
all files for diagnosis if it refuses. It retains a protected
`events.<id>.damaged` copy, installs a fresh generation beginning with
`history_gap` and leaves the warning visible. A prior cursor belongs to the
old generation. Start explicitly after reviewing the repair.

### Recovery and compatibility

The supervisor allows four unexpected failures. It waits 0.4, 0.8 and 1.6 seconds
between attempts. A launch that misses the 40-second readiness deadline consumes
an attempt. Invalid settings and incompatible required providers fail immediately.
Only 60 continuous seconds of ready operation restore the automatic budget.
This gives a slow Windows startup time to finish while keeping short-lived
launches and long outages from earning more retries. Failure history survives
operator stops and restarts. After a terminal failure, repair the reported cause,
run `reset` to clear the budget and then `start`.

The optional provider has a separate budget of three restart attempts. The
backend waits one second after a disconnect and backs off for 2, 4 and 8 seconds
after failed starts. Only 60 continuous seconds of readiness after the provider
passes compatibility and capability checks restore all three attempts. A
disconnect restarts the clock. If the budget runs out, status reports
`provider retries exhausted`. Ordinary CPU diagnostics remain available.
Repair the provider and restart the backend to try again.

Worker recovery is independent of both budgets. Each registered type
shares a rolling history across its instances.
During operation each lost worker or failed replacement counts once. A loss
ages out after 60 seconds. The fourth loss in that window takes just that type
out of service. The backend continues serving other types on the same launch.
An already committed diagnostic can still replay its receipt.

Check `status` or the desktop for the affected type and reason. In
`worker_catalog.types`, `available` indicates whether another instance can serve
work, and `retry_after_seconds` counts down to the next attempt. After 60
seconds the backend starts one replacement. Zero means it is waiting for
readiness. A failed probe starts another 60-second cooldown. Once ready,
the worker can serve requests while any remaining capacity is restored.
Retry an interrupted diagnostic with its saved name. If failures repeat,
inspect the worker events in the backend JSONL log and repair the command
or its environment. Stop cancels recovery. Releasing the GPU disables all
GPU types even when a worker is missing. Re-enabling respects any remaining
cooldown.

| Status | Operator action |
| --- | --- |
| `stale` | The supervisor lock is free. Use `stop` to drain a surviving backend. If both locks are free, `reset` also repairs the record. Both leave the runtime stopped and preserve prior failures. Use `start` explicitly. |
| `recovering` | Wait for supervision. Refresh status to see readiness or a failure reason. |
| `unavailable` | Retry status. If health remains unavailable, use `stop` and inspect the log. |
| `conflict` | Match the running deployment and API, or explicitly stop it before switching. |

Status observes Windows byte locks and authenticated health without starting a
process or rewriting state. Never kill a process using a PID from a saved file.
Repair requires exclusive ownership of both runtime locks. Stop requests target
one launch. After sign-out or reboot, start the database separately if needed.

The CLI and desktop check the API major, launch and `ENABLE_PYTHIA_CORE`
before looking up a receipt, submitting a diagnostic or changing GPU state.
A temporary provider outage in a matching deployment still allows ordinary CPU
diagnostics.
Rebuild both clients together after a contract package change.
Both mutation RPCs require the current health response's
`launch` in `x-pythia-launch` metadata. A replacement backend rejects an old
request until the client reconnects and verifies the new launch.

The [v1 runtime contracts](docs/runtime-v1.md) define optional worker catalogs,
resource samples and event history. Use capability presence to detect support.
This host supplies all three capabilities. The CLI lists keys, labels and
availability in `status`. Run `diagnose NAME WORKER_KEY` for an available
key. On older hosts without device declarations the new clients offer
built-in workers for fresh work. Retained requests still support exact retry
and receipt lookup.

`status` and the desktop receive the same [resource samples](docs/runtime-v1.md#resource-samples).
`resources.machine` covers all processors and physical RAM. `resources.job`
covers the backend and descendants against the configured memory cap.
`resources.gpu` covers the entire configured device when it can be identified.
It can be busy while the GPU worker is off. A missing reading is unavailable.
Check each observation time before using it. Byte counts and timestamps are
exact decimal strings. No diagnostic or GPU activation is needed to read them.

**Research Overview** shows service and worker status beside the three scopes.
Machine CPU and backend job CPU both use whole-machine capacity as their
denominator. Job memory is committed memory against the configured job limit.
The status bar shows machine CPU, machine RAM in use and device utilization.
GPU readiness describes worker capacity separately. One eligible GPU type in
the catalog is enough, even if the built-in GPU worker is recovering. Older
hosts without a catalog show built-in capacity. Provider disabled is a normal
state. A lost connection to an enabled provider appears separately.

The desktop marks each scope stale if its sample was over three seconds old
when the native application received it. A window opened later uses that same
receipt time. A future timestamp shows a clock mismatch. Missing readings show
**Unavailable**, while measured zeros display as `0%` or `0 B`. Select any
health item on the status bar for **Runtime Diagnostics** in Settings. Secondary
windows open the same diagnostics directly. Expand **Sample details** for the
UTC observation, decimal timestamp, utilization and exact byte counters.
**Get receipt** reads by saved request name even when the selected worker is
unavailable. A miss leaves the request unsubmitted. Diagnostic checks never
populate the research panels or market data inventory.

## Live tests and optional acceleration

Set `PYPYTHIA_PGBIN` as above, then run `pwsh -NoProfile -File .\tools\check.ps1 -Live`.
Tests create a separate temporary cluster, launch a hidden debug WebView, interrupt
test processes and stop the cluster. Run in a normal interactive Windows session
that permits child processes to detach. Live checks also work with `-Offline`.

For an optional CUDA 12.x installation, prepare a separate GPU environment before
starting the backend. Refresh it from the same lock on each contract upgrade.
The GPU check verifies its installed bindings as well. The CPU build has no
CuPy requirement.

```powershell
$gpu = Join-Path $env:LOCALAPPDATA 'PyPythia\gpu-env'
$env:UV_PROJECT_ENVIRONMENT = $gpu
try { uv sync --locked --extra gpu --no-dev --python 3.15 --link-mode copy }
finally { Remove-Item Env:UV_PROJECT_ENVIRONMENT }
$env:PYPYTHIA_GPU_PYTHON = Join-Path $gpu 'Scripts\python.exe'
pwsh -NoProfile -File .\tools\check.ps1 -Live -Gpu
```

On a running, configured host use `gpu-on`, `diagnose device gpu` and `gpu-off`.
Stop and start the host to change environments. The optional v1 provider is disabled
by default. Enabling it now requires a dedicated worker command alongside
the provider installation. See [Worker configuration and v1 pipes](docs/workers.md)
and [Provider launch and authenticated diagnostics](docs/providers.md) for
installation, generated interfaces, retry behavior and verification. The public build
and tests need no external provider configuration.

## What runs where

- `frontend/` contains the React research shell, Grafloria diagnostics and Tauri host.
  `cli/` and Tauri use `client/` for request persistence and authenticated gRPC.
- `contracts/proto/` holds verified copies of the released v1 API. `backend/server.py` wires up one
  backend process. Within it, `backend/api/` authenticates gRPC calls and
  translates requests and responses. `backend/research_engine/` coordinates
  diagnostic submissions, durable replay and status via injected capabilities.
  `backend/workers/host.py` owns the pool and optional provider lifecycle.
- `backend/market_data/` publishes and verifies the immutable synthetic fixture.
  Its [monthly HistData adapter](docs/histdata.md) validates a synthetic ZIP
  and reports quality without starting the runtime or publishing rows.
  `backend/domain/` defines [FX time and replay rules](docs/market-time.md)
  alongside diagnostic validation and retry rules, with packages
  reserved for expressions, indicators, strategy, backtesting and statistics.
- `backend/adapters/` handles Windows locks and containment, supervision,
  runtime files, loopback transport and the PostgreSQL ledger. Host code and
  tests import `backend.adapters.rpc` and `backend.adapters.runtime` directly.
  The `backend.database`, `backend.lifecycle`, `backend.server` and `backend.worker`
  entry points keep their module names. Providers use the generated interfaces
  and receive their launch data over stdin.
- `backend/workers/` manages persistent child processes. A Windows Job Object
  contains the backend and its children. One CPU worker starts by default.
  GPU execution is opt-in. PostgreSQL and the detached supervisor run outside
  the job. The supervisor owns startup and bounded recovery.

Only synthetic diagnostics run here. Scheduling long experiments, checkpointing,
backtesting, market feeds, trading and model calls are outside this build.
