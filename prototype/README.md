# Native Windows feasibility probe

Experimental branch for issue #1. All inputs are generated integers. Use only a private, disposable local test directory. No installer, Windows service, persistent scheduled task or global configuration is required.

## Build on Windows 11 x64

Use a normal PowerShell session in this directory. Prerequisites used here include CPython 3.15 x64, uv, Rust/Cargo 1.93 MSVC, the C++ build tools and Windows SDK, WebView2, and native PostgreSQL 17 binaries. The Rust build supplies protoc. Use [EDB's Windows ZIP](https://www.enterprisedb.com/download-postgresql-binaries) and verify its published checksum. The tested build was `postgresql-17.12-4-windows-x64-binaries.zip` with SHA-256 `a8cc32b7b87f849fe02f53a07a08f5f3fea1941bd607d347f1454e0502806a08`. Extract `pgsql/bin`, `pgsql/share` and `pgsql/lib` under your scratch folder. No existing cluster is used.

```powershell
$scratch = 'K:\probe-lab'   # change to your local, non-repository directory
$env:PROBE_SOURCE = $PWD.Path
$env:PROBE_HOME = Join-Path $scratch 'run01'  # must be absent before init
$env:PROBE_PGBIN = Join-Path $scratch 'pgsql\bin'
$env:WEBVIEW2_USER_DATA_FOLDER = Join-Path $env:PROBE_HOME 'webview'
$env:ENABLE_PYTHIA_CORE = 'false'
uv sync --locked --python 3.15 --no-python-downloads --link-mode copy
$py = $env:PROBE_PYTHON = (Resolve-Path .venv\Scripts\python.exe).Path
& $py -m grpc_tools.protoc -I. --python_out=. --grpc_python_out=. probe.proto
& $py -m pytest -q test_modules.py
Push-Location desktop
cargo build --locked -j 4
Pop-Location
$desk = (Resolve-Path desktop\target\debug\pythia-probe.exe).Path
& $py provision.py init
```

Check each exit code. Run `init` once. It creates an owner/SYSTEM-only directory, ephemeral loopback ports, secrets, a 14-day local TLS certificate, a SCRAM PostgreSQL cluster, schema and Parquet input. It starts the database. Use `provision.py start` on later runs after stopping it. Recreate the disposable home after certificate expiry. Never publish a runtime directory.

## Use

```powershell
& $desk start
& $desk submit demo1 96 210 cpu
& $desk status demo1
& $desk history
& $desk desktop
```

The same debug executable has a CLI and a Tauri WebView2 client. Use `pause ID`, `resume ID`, `cancel ID`, `restart` or `stop` with the CLI. Reuse the same ID and parameters to retry a submission. The desktop creates a new ID on each submit. Closing it disconnects. Use `status` to observe a backend without starting one. After `stop` wait for supervisor exit before a new start or configuration change. Inspect `diagnostic.log`, `failed.json` and per-process JSONL after persistent failure. Correct the cause, then use `& $py lifecycle.py reset` and `& $desk start`. Reset clears the failure marker only.

The controller starts an independent supervisor on demand. It waits on the backend process, backs off on unexpected exits and stops on the fourth failure in 60 seconds or a fatal configuration error. A Windows Job Object contains the backend and workers. The design assumes a signed-in, awake session and a launcher that permits breakaway. Neither supervisor nor database is itself supervised. Workers use one to four CPU processes, below-normal priority, and single-thread numerical settings. The 4 GiB job commit limit excludes the supervisor, clients and database.

`research.py` owns selection, scoring and ranking. `market.py` owns file publication and reading. Run `test_modules.py` without starting the stack. `store.py` implements transactional submission, ownership, guarded completion and recovery. `probe.proto` is the wire contract. The optional provider interface requires an explicit enabled flag, `PROBE_PROVIDER_PYTHON` and `PROBE_PROVIDER`, capability version 1 and a compatible worker module. The default runs independently.

## Optional GPU

Use only an idle compatible device with a working CUDA 12 toolchain and `nvidia-smi` already available. In the same session, before launching the backend, create a second environment.

```powershell
$env:UV_PROJECT_ENVIRONMENT = Join-Path $scratch 'gpu-env'
uv sync --locked --python 3.15 --no-python-downloads --extra gpu --no-dev --link-mode copy
$env:PROBE_GPU_PYTHON = Join-Path $env:UV_PROJECT_ENVIRONMENT 'Scripts\python.exe'
Remove-Item Env:UV_PROJECT_ENVIRONMENT
$env:CUPY_CACHE_DIR = Join-Path $env:PROBE_HOME 'cupy'
```

Use `gpu-on`, `submit gpu1 72 300 gpu` and `gpu-off`. Release drains the current batch, retires that worker and leaves pending GPU work eligible on re-enable. The pool cap applies to CuPy allocations only.

## Repeatable verification

Use a **freshly initialized** home, with only its database running. The following tests deliberately terminate owned processes, create synthetic faults and restart the disposable cluster. Use normal Python with assertions enabled. No other clients should use this home. Stop on any error.

```powershell
& $py -c "from common import read,write; write('settings.json',read('settings.json')|dict(tests=True))"
& $py -u verify.py clients crashes controls quiet
& $py -u measure.py speed
& $py -u measure.py gpu gpu-loss  # optional GPU only, includes deliberate worker loss
& $py -u measure.py storage
& $py -B lock_check.py arm
# After arm exits, close clients, lock within five minutes and stay locked for 45 seconds.
# Unlock, restore the session variables if needed, then run
& $py -B lock_check.py check
```

`clients` covers P02–P07 and P09 with an actual hidden WebView and transient console. `crashes` and `quiet` cover P10–P14 and P18. Only the supervisor relaunches a failed backend. `controls` covers intentional operations, failed workers, P15 and P16. `speed` covers P17, `gpu` P19–P21, `storage` P26. P25 is checked across suite shutdowns. P08 uses Windows session state during commits and injects one exit after six seconds locked. Use `lock_check.py disarm` for an abandoned trial. P01 is a fresh build with the locked manifests. Provider checks P22–P24 live with the optional implementation.

Read `checks.jsonl` for assertions and measurements, `<pid>.jsonl` for lifetimes and batches, and `history` for recent durable events. Test mode enables crash hooks. Never use it with real data. No long-run or power-loss claims follow from these probes.

## Stop and remove

If a backend is running, issue `& $desk stop` and let the supervisor and workers exit. Close the desktop. Then issue `& $py provision.py stop`. Confirm the dedicated cluster is stopped with `& "$env:PROBE_PGBIN\pg_ctl.exe" status -D "$env:PROBE_HOME\data"`. Archive only selected non-secret evidence. Delete only the verified disposable home, optional GPU environment and extracted binaries you created. The virtual environment, generated Python bindings and Cargo target are rebuildable. Close the shell to discard session variables.
