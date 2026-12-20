# PyPythia

PyPythia is a local Windows research application. This development build exercises the
runtime with a fixed dataset of 65,536 integers. The desktop and CLI connect to the same
backend. You can run the entire CPU path from this checkout alone.

## Local build and verification

Use a short local path, Windows 11 x64, PowerShell 7.4+, CPython 3.15 x64, uv, Node 24
with npm, stable Rust MSVC with rustfmt and Clippy, Visual Studio C++ Build Tools,
a Windows SDK and WebView2. The toolchains tested locally include Python 3.15.1,
uv 0.10.10 and Rust 1.93.0. Use a shell with no active virtual environment.

```powershell
pwsh -NoProfile -File .\tools\check.ps1
```

This installs the locked CPU dependencies in `.venv`, generates the Python API,
checks types and formatting, builds the Vite bundle and both Rust clients, and runs
the CPU tests without live services. Cargo generates its own bindings. After a schema edit, run
`.venv\Scripts\python.exe tools\generate.py` and rebuild the Rust workspace.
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

## Run a local diagnostic

Use a native PostgreSQL 17 binary distribution with its matching `bin`, `lib` and
`share` directories. Development was tested with 17.12. Point the variables below
at its binary directory and a **new** local NTFS directory outside Git, respectively.
No existing database is adopted. Initialization creates a restricted data directory,
generates credentials, chooses loopback ports, starts its own cluster, and publishes
one synthetic Parquet file. Use your regular Windows account.

```powershell
$env:PYPYTHIA_PGBIN = 'C:\tools\pgsql\bin'
$env:PYPYTHIA_HOME = Join-Path $env:LOCALAPPDATA 'PyPythia\dev-01'
$env:ENABLE_PYTHIA_CORE = 'false'
$python = '.\.venv\Scripts\python.exe'
$cli = '.\target\debug\pythia.exe'
& $python -m backend.database init
& $cli status
& $cli start
& $cli diagnose sample cpu
& $cli diagnose sample cpu
Start-Process -FilePath .\target\debug\pythia-desktop.exe
```

Both requests return one receipt with checksum `2147450880`. A request name
binds the dataset and executor. To retry after a client failure, reuse that name
and executor. Choose a new name for new work. The Rust client saves the UUID and
request on NTFS before sending it. PostgreSQL commits the receipt before the reply.
The acceptance test interrupts the client while the insert is blocked, starts a
fresh client, checks for one committed receipt and rejects changed inputs.

The first desktop launch can start the backend. Closing the window leaves supervision
active in the signed-in, awake session. `status` only reads state. `restart` replaces
the backend. An explicit `stop` persists across desktop launches. PostgreSQL has
an independent lifetime. To finish a session, close the UI and run

```powershell
& $cli stop
& $python -m backend.database stop
```

On subsequent sessions restore the same environment, start PostgreSQL with
`& $python -m backend.database start` and run `& $cli start`. A failed startup
may require repair and `& $cli reset` before starting. Check `state.json`,
`backend.log`, per-process JSONL and `postgres.log` locally. Keep the entire
runtime directory confidential. RPC uses loopback TLS with separate bearer tokens.
Any process with your Windows identity is within the trust boundary. The development
certificate lasts 14 days. Use a fresh disposable runtime after expiry.

## Live tests and optional acceleration

Set `PYPYTHIA_PGBIN` as above, then run `pwsh -NoProfile -File .\tools\check.ps1 -Live`.
Tests create a separate temporary cluster, launch a hidden debug WebView, interrupt
test processes and stop the cluster. Run in a normal interactive Windows session
that permits child processes to detach. Live checks also work with `-Offline`.

For an optional CUDA 12.x installation, prepare a separate GPU environment before
starting the backend. The CPU build has no CuPy requirement.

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
by default. Explicit enablement requires a compatible installation. The public build
and tests need no provider configuration.

## What runs where

- `frontend/` contains the React and Grafloria diagnostic view and Tauri host.
  `cli/` and Tauri use `client/` for request persistence and authenticated gRPC.
- `contracts/proto/` is the source for the v1 API. `backend/server.py` composes
  the API, diagnostic policy, PostgreSQL ledger and worker pool. `market.py`
  publishes and checks the versioned fixture.
- A detached supervisor owns startup and bounded recovery. A Windows Job Object
  contains the backend and its children. One persistent CPU worker starts by
  default. GPU execution is opt-in. PostgreSQL and the supervisor remain outside
  the job.

Only synthetic diagnostics run here. Scheduling long experiments, checkpointing,
backtesting, market feeds, trading and model calls are outside this build.
