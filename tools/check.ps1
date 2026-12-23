#requires -Version 7.4
[CmdletBinding()]
param([switch]$Live, [switch]$Gpu, [switch]$Offline)
$ErrorActionPreference = 'Stop'
$PSNativeCommandUseErrorActionPreference = $true
if ($Gpu -and (-not $Live -or -not $env:PYPYTHIA_GPU_PYTHON)) {
    throw 'Use -Live -Gpu with PYPYTHIA_GPU_PYTHON set.'
}
if ($Live -and -not $env:PYPYTHIA_PGBIN) { throw 'Set PYPYTHIA_PGBIN first.' }
if ($env:UV_PROJECT_ENVIRONMENT) { throw 'Unset UV_PROJECT_ENVIRONMENT for the CPU build.' }
if ($Offline) {
    $env:UV_OFFLINE = 'true'
    $env:NPM_CONFIG_OFFLINE = 'true'
    $env:CARGO_NET_OFFLINE = 'true'
    $env:RUSTUP_AUTO_INSTALL = '0'
}

Push-Location -LiteralPath "$PSScriptRoot\.."
try {
    $bootstrap = uv python find --offline --no-python-downloads 3.15
    & $bootstrap -I -B tools/contracts.py --lock-only
    uv sync --locked --python 3.15 --no-python-downloads --link-mode copy
    $python = '.\.venv\Scripts\python.exe'
    & $python -I -B tools/contracts.py --prepare
    if ($Gpu) { & $env:PYPYTHIA_GPU_PYTHON -I -B tools/contracts.py }
    & $python -m ruff check backend tests tools
    & $python -m ruff check --select D --config 'lint.pydocstyle.convention="google"' backend tools
    & $python -m ruff format --check backend tests tools
    & $python -m mypy backend tools
    Push-Location frontend
    try {
        npm ci --no-fund --no-audit
        npm run lint
        npm exec --offline -- prettier --check src
        npm test
        npm run build
    } finally { Pop-Location }
    cargo fmt --all -- --check
    cargo build --workspace --locked -j 4
    cargo test --workspace --locked -j 4
    cargo clippy --workspace --all-targets --locked -j 4 -- -D warnings
    $env:PYPYTHIA_LIVE = [int]$Live.IsPresent
    $env:PYPYTHIA_TEST_GPU = [int]$Gpu.IsPresent
    & $python -m pytest -q
} finally { Pop-Location }
