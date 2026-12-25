"""Exercise the real verifier against disposable installations without touching the cache."""

import json
import shutil
import subprocess
import sys
from importlib.metadata import distribution
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SITE = Path(".venv/Lib/site-packages")
PACKAGE = SITE / "pythia_api"
METADATA = SITE / "pypythia_grpc-1.1.0.dist-info/METADATA"
FIXTURE = Path("contracts/fixtures/health-mixed.json")
SCHEMA = Path("contracts/proto/pythia_api/v1/platform.proto")


@pytest.fixture
def project(tmp_path):
    for name in ("tools/contracts.py", "tools/contract-release.json", "pyproject.toml", "uv.lock"):
        dest = tmp_path / name
        dest.parent.mkdir(exist_ok=True)
        shutil.copyfile(ROOT / name, dest)
    subprocess.run(
        ["uv", "venv", "--offline", "--no-python-downloads", "--python", sys.executable, ".venv"],
        cwd=tmp_path,
        check=True,
    )
    source = distribution("pypythia-grpc")
    shutil.copytree(str(source.locate_file("pythia_api")), tmp_path / PACKAGE)
    (tmp_path / METADATA).parent.mkdir()
    (tmp_path / METADATA).write_text(source.read_text("METADATA"), encoding="utf-8")
    return tmp_path


def run(project, *args):
    return subprocess.run(
        [project / ".venv/Scripts/python.exe", "-I", "-B", "tools/contracts.py", *args],
        cwd=project,
        capture_output=True,
        text=True,
        timeout=15,
    )


def test_materializes_only_locked_resources(project):
    assert run(project).returncode != 0
    assert run(project, "--prepare").returncode == 0
    folder = project / "contracts"
    files = [p for p in folder.rglob("*") if p.is_file()]
    assert len(files) == 7
    for path in files:
        assert path.read_bytes() == (project / PACKAGE / path.relative_to(project)).read_bytes()
    assert run(project).returncode == 0


@pytest.mark.parametrize(
    "path,change,reason",
    [
        (METADATA, "version", "installed pypythia-grpc"),
        (PACKAGE / "v1/worker_pb2.py", "append", "worker_pb2.py"),
        (PACKAGE / "v1/platform_pb2_grpc.py", "append", "platform_pb2_grpc.py"),
        (PACKAGE / "v1/market_pb2_grpc.py", "append", "market_pb2_grpc.py"),
        (PACKAGE / "v1/market_pb2.pyi", "remove", "market_pb2.pyi"),
        (PACKAGE / "contracts/fixtures/market-reads.json", "remove", "market-reads.json"),
        (PACKAGE / "contracts/proto/pythia_api/v1/market.proto", "append", "market.proto"),
        (PACKAGE / "v1/stale_pb2.py", "append", "stale_pb2.py"),
        (PACKAGE / FIXTURE, "append", "health-mixed.json"),
        (PACKAGE / SCHEMA, "remove", "platform.proto"),
        (Path("pythia_api/v1/platform_pb2.py"), "append", "checkout-local"),
        (Path("uv.lock"), "digest", "uv.lock"),
        (Path("uv.lock"), "url", "uv.lock"),
        (Path("pyproject.toml"), "url", "pyproject.toml"),
    ],
)
def test_reject_drift_before_extraction(project, path, change, reason):
    target = project / path
    if change == "remove":
        target.unlink()
    elif change == "version":
        target.write_text(target.read_text().replace("Version: 1.1.0", "Version: 1.0.0"))
    elif change == "url":
        target.write_text(target.read_text().replace("/download/1.1.0/", "/download/other/"))
    elif change == "digest":
        digest = json.loads((project / "tools/contract-release.json").read_bytes())["sha256"]
        target.write_text(target.read_text().replace(digest, "f" * 64))
    else:
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("ab") as stream:
            stream.write(b"\n")
    result = run(project, "--prepare")
    assert result.returncode and reason in result.stderr
    assert not (project / "contracts").exists()


@pytest.mark.parametrize(
    "path",
    [
        FIXTURE,
        SCHEMA,
        Path("contracts/stale.proto"),
        Path("contracts/fixtures/market-reads.json"),
        Path("contracts/proto/pythia_api/v1/market.proto"),
    ],
)
def test_never_silently_overwrite_stale_client_inputs(project, path):
    assert run(project, "--prepare").returncode == 0
    (project / path).write_bytes(b"stale")
    for args in ((), ("--prepare",)):
        result = run(project, *args)
        assert result.returncode and path.name in result.stderr
        assert (project / path).read_bytes() == b"stale"
