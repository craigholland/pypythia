"""Fault injection at the synthetic v1 publication and consumption boundaries."""

import hashlib
import json
import stat
import subprocess
import sys
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from backend.market_data import fixture


@pytest.fixture
def root(tmp_path):
    for name in ("Staging", "Published", "Manifests"):
        (tmp_path / name).mkdir()
    return tmp_path


def captured_version(root):
    (directory,) = (root / "Published").iterdir()
    return directory.name


@pytest.mark.parametrize("boundary", ["directory", "file", "before_manifest", "committed"])
def test_interruption(root, monkeypatch, boundary):
    mkdir, rename = Path.mkdir, Path.rename

    def create(self, *args, **kwargs):
        mkdir(self, *args, **kwargs)
        if boundary == "directory" and self.parent == root / "Published":
            raise InterruptedError

    def install(self, target):
        publishing = target.parent == root / "Manifests"
        if publishing and boundary == "before_manifest":
            raise InterruptedError
        installed = rename(self, target)
        if (publishing and boundary == "committed") or (not publishing and boundary == "file"):
            raise InterruptedError
        return installed

    with monkeypatch.context() as patch:
        patch.setattr(Path, "mkdir", create)
        patch.setattr(Path, "rename", install)
        with pytest.raises(InterruptedError):
            fixture.publish(root)
    version = captured_version(root)
    assert not list((root / "Staging").iterdir())
    target = root / fixture.manifest(version)["path"]
    before = target.stat().st_ino if target.exists() else None
    if boundary == "committed":
        entry = root / "Manifests" / f"{version}.json"
        original = entry.stat().st_ino
        with pytest.raises(FileExistsError, match="already published"):
            fixture.publish(root)
        assert entry.stat().st_ino == original
    else:
        with pytest.raises(FileNotFoundError):
            fixture.resolve(root, version)
        assert fixture.publish(root) == version
    final = fixture.resolve(root, version)
    if before is not None:
        assert final.stat().st_ino == before
    assert not final.stat().st_mode & stat.S_IWRITE


def test_live_claim_and_abrupt_process_exit(root):
    script = """
import sys
from pathlib import Path
from backend.market_data import fixture
rename = Path.rename
def pause(self, target):
    result = rename(self, target)
    if target.name == 'sample.parquet':
        print(target.parent.name, flush=True)
        sys.stdin.readline()
    return result
Path.rename = pause
fixture.publish(Path(sys.argv[1]))
"""
    from concurrent.futures import ThreadPoolExecutor

    with (
        ThreadPoolExecutor(1) as pool,
        subprocess.Popen(
            [sys.executable, "-B", "-c", script, str(root)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            text=True,
        ) as producer,
    ):
        try:
            version = pool.submit(producer.stdout.readline).result(timeout=15).strip()
            assert version == captured_version(root)
            target = root / fixture.manifest(version)["path"]
            installed = target.stat().st_ino
            with pytest.raises((FileExistsError, PermissionError)):
                fixture.publish(root)
            with pytest.raises(FileNotFoundError):
                fixture.resolve(root, version)
            assert producer.poll() is None
            assert fixture.resolve(root, fixture.publish(root, 1)) != target
        finally:
            producer.kill()
            producer.wait(timeout=5)
    assert fixture.publish(root) == version
    assert fixture.resolve(root, version).stat().st_ino == installed


@pytest.mark.parametrize("problem", ["unknown", "corrupt", "linked", "bad_manifest"])
def test_ambiguous_data_is_preserved(root, monkeypatch, problem):
    def interrupt(*args, **kwargs):
        raise InterruptedError

    with monkeypatch.context() as patch:
        patch.setattr(Path, "chmod", interrupt)
        with pytest.raises(InterruptedError):
            fixture.publish(root)
    version = captured_version(root)
    final = root / fixture.manifest(version)["path"]
    entry = root / "Manifests" / f"{version}.json"
    match problem:
        case "unknown":
            (final.parent / "extra").write_bytes(b"evidence")
        case "corrupt":
            final.write_bytes(b"unverified")
        case "linked":
            (root / "other").hardlink_to(final)
        case "bad_manifest":
            entry.write_text("{}")
    before = {p: (p.read_bytes(), p.stat().st_mode) for p in root.rglob("*") if p.is_file()}
    with pytest.raises((FileExistsError, ValueError)):
        fixture.publish(root)
    assert {p: (p.read_bytes(), p.stat().st_mode) for p in root.rglob("*") if p.is_file()} == before
    with pytest.raises((FileNotFoundError, ValueError)):
        fixture.resolve(root, version)


def install(root, table):
    staged = root / "Staging" / "input.parquet"
    pq.write_table(table, staged)
    version = hashlib.sha256(staged.read_bytes()).hexdigest()
    metadata = fixture.manifest(version)
    target = root / metadata["path"]
    target.parent.mkdir()
    staged.rename(target)
    (root / "Manifests" / f"{version}.json").write_text(json.dumps(metadata))
    return target, version


@pytest.mark.parametrize("nullable", [True, False])
def test_required_and_legacy_optional_fields(root, nullable):
    field = pa.field("x", pa.int64(), nullable=nullable)
    start = 2**31 - 1
    table = pa.table([range(start, start + fixture.ROWS)], schema=pa.schema([field]))
    target, version = install(root, table)
    assert fixture.resolve(root, version) == target
    assert int(fixture.load(target, version)[-1]) == start + fixture.ROWS - 1


@pytest.mark.parametrize(
    "problem",
    ["name", "extra", "type", "null", "short", "order", "duplicate", "negative", "offset"],
)
def test_correct_digest_cannot_authorize_an_incompatible_schema(root, problem):
    values = list(range(fixture.ROWS))
    match problem:
        case "null":
            values[3] = None
        case "short":
            values.pop()
        case "order":
            values[4], values[5] = values[5], values[4]
        case "duplicate":
            values[7] = values[6]
        case "negative":
            values = [i - 1 for i in values]
        case "offset":
            values = [i + 2**31 for i in values]
    column = pa.array(values, type=pa.int32() if problem == "type" else pa.int64())
    columns = {"y" if problem == "name" else "x": column}
    if problem == "extra":
        columns["y"] = column
    target, version = install(root, pa.table(columns))
    with pytest.raises(ValueError):
        fixture.resolve(root, version)
    with pytest.raises(ValueError):
        fixture.load(target, version)
