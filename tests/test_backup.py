"""Preflight must reject damaged sets and unsuitable targets before database initialization."""

import hashlib
import os
import sys
from uuid import uuid4

import pytest

from backend import backup, database
from backend.adapters import backup_files as files
from backend.adapters import database as cluster
from backend.adapters.paths import Storage
from backend.domain.exposure import Period


@pytest.fixture
def prepared(tmp_path, monkeypatch):
    monkeypatch.delenv("PYPYTHIA_HOME", raising=False)
    monkeypatch.setenv("PYPYTHIA_RUNTIME", str(tmp_path / "new" / "Runtime"))
    monkeypatch.setattr(backup, "independent", lambda *_: "test")
    disk = tmp_path / "disk"
    key = uuid4().hex
    folder = disk / "Sets" / key
    path = folder / "Datasets/Manifests/version.json"
    path.parent.mkdir(parents=True)
    path.write_bytes(b"synthetic")
    record = {
        "id": key,
        "files": {"Datasets/Manifests/version.json": hashlib.sha256(path.read_bytes()).hexdigest()},
        "tables": {},
        "credentials": {"token": "secret-sentinel"},
    }
    files.seal(folder, record)
    assert files.verified(folder, key) == record
    assert b"secret-sentinel" not in (folder / "backup.dpapi").read_bytes()
    return disk, key, folder, path


@pytest.mark.parametrize(
    "fault", ["manifest", "metadata", "missing", "extra", "linked", "wrong-set"]
)
def test_corrupt_sets_never_create_roots(prepared, tmp_path, fault):
    disk, key, folder, path = prepared
    if fault == "manifest":
        path.write_bytes(b"changed")
    elif fault == "metadata":
        marker = folder / "backup.dpapi"
        data = bytearray(marker.read_bytes())
        data[len(data) // 2] ^= 1
        marker.write_bytes(data)
    elif fault == "missing":
        path.unlink()
    elif fault == "extra":
        (folder / "extra.bin").touch()
    elif fault == "linked":
        os.link(path, tmp_path / "other")
    else:
        key = uuid4().hex
        folder.rename(folder.parent / key)
    with pytest.raises(ValueError):
        backup.restore(disk, key, (Period(1, 2),))
    assert not (tmp_path / "new").exists()


def test_restore_cli_reports_failed_cleanup_without_driver_details(tmp_path, monkeypatch, capsys):
    target = Storage(tmp_path / "Runtime", tmp_path / "PostgreSQL", tmp_path / "Datasets")
    target.data.mkdir(parents=True)
    marker = target.data / "postmaster.pid"

    def failed_stop(action, storage, cfg):
        raise OSError("private stop detail")

    def failed_restore(*args):
        error = TimeoutError("Lost activation acknowledgment")
        error.add_note("private driver note")
        error.add_note(cluster.RecoveryNote.LOGIN)
        error.add_note(cluster.RecoveryNote.PHASE)
        cluster.stop_failed(target, {}, error)
        raise error

    monkeypatch.setattr(cluster, "_control", failed_stop)
    monkeypatch.setattr(database, "restore", failed_restore)
    argv = "database restore --backup-root test --set test --at-risk-us 1 2".split()
    monkeypatch.setattr(sys, "argv", argv)
    marker.touch()
    try:
        with pytest.raises(SystemExit) as exit_info:
            database.main()
    finally:
        marker.unlink()
    assert exit_info.value.code == 2
    output = capsys.readouterr()
    assert not output.out
    assert "Lost activation acknowledgment" in output.err
    assert "login is disabled" in output.err
    assert "building phase" in output.err
    assert "PostgreSQL shutdown is unconfirmed" in output.err
    assert "private" not in output.err


@pytest.mark.parametrize("root", ["Runtime", "PostgreSQL", "Datasets"])
def test_nonempty_root_preserves_every_byte(prepared, tmp_path, root):
    disk, key, _, _ = prepared
    parent = tmp_path / "new"
    old = parent / root / "keep"
    old.parent.mkdir(parents=True)
    old.write_bytes(b"must remain")
    with pytest.raises(ValueError, match="empty"):
        backup.restore(disk, key, (Period(1, 2),))
    assert list(parent.iterdir()) == [old.parent]
    assert old.read_bytes() == b"must remain"


@pytest.mark.parametrize("name", ["../foreign", "name", ".partial-abc", "C:/other", "0" * 31])
def test_no_paths_or_partial_sets(prepared, tmp_path, name):
    disk, _, _, _ = prepared
    with pytest.raises(ValueError, match="backup ID"):
        backup.restore(disk, name, (Period(3, 5),))
    assert not (tmp_path / "new").exists()


def test_overlap_and_missing_risk_window(prepared, tmp_path):
    disk, key, _, _ = prepared
    with pytest.raises(ValueError, match="affected"):
        backup.restore(disk, key, ())
    with pytest.raises(ValueError, match="non-overlapping"):
        backup.restore(disk, key, (Period(3, 5),), tmp_path / "new" / "Runtime" / "cluster")
    assert not (tmp_path / "new").exists()
