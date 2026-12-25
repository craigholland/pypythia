"""Protect backup metadata and verify an exact, non-redirected tree of durable files."""

import base64
import hashlib
import json
import os
import re
import shutil
import stat
from itertools import chain
from pathlib import Path

import pywintypes
import win32crypt

from backend.adapters import loopback, snapshot
from backend.adapters.paths import Storage

_SEAL = "backup.dpapi"
_LABEL = "PyPythia backup v1"
_CREDENTIALS = ("admin.password", "db.password", "token", "tls.key", "tls.pem")


def ordinary(path: Path, *, directory: bool = False) -> None:
    """Reject links, redirects, non-regular entries and shared file identities."""
    info = path.lstat()
    if (
        info.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT
        or path.resolve() != path
        or (
            not stat.S_ISDIR(info.st_mode)
            if directory
            else not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
        )
    ):
        raise ValueError("Expected ordinary private backup storage")


def _tree(root: Path):
    """Walk only direct entries. Reject redirects before descent."""
    ordinary(root, directory=True)
    for child in root.iterdir():
        if child.is_dir():
            yield from _tree(child)
        else:
            ordinary(child)
            yield child


def file_digest(path: Path) -> str:
    """Hash the complete file rather than re-encoding decoded rows."""
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _copy(source: Path, target: Path) -> None:
    """Create one new file and flush it before it can be certified."""
    ordinary(source)
    target.parent.mkdir(parents=True, exist_ok=True)
    ordinary(target.parent, directory=True)
    with source.open("rb") as stream, target.open("xb") as out:
        shutil.copyfileobj(stream, out)
        out.flush()
        os.fsync(out.fileno())


def credentials(root: Path) -> dict[str, str]:
    """Capture the selected TLS identity and secrets without following aliases."""
    directory = root / "Credentials"
    ordinary(directory, directory=True)
    if {path.name for path in directory.iterdir()} != set(_CREDENTIALS):
        raise ValueError("Resolve credential rotation or unknown files before backup")
    result = {}
    for name in _CREDENTIALS:
        path = directory / name
        ordinary(path)
        data = path.read_bytes()
        if name not in {"tls.key", "tls.pem"} and not re.fullmatch(b"[a-f0-9]{64}", data):
            raise ValueError("Unexpected local credential")
        result[name] = base64.b64encode(data).decode("ascii")
    loopback.verify_pair(directory)
    return result


def unpack(record: dict) -> dict[str, bytes]:
    """Decode only the five credentials installed by this build."""
    return {
        name: base64.b64decode(record["credentials"][name], validate=True) for name in _CREDENTIALS
    }


def capture(storage: Storage, folder: Path, markets: dict[Path, str]) -> dict[str, str]:
    """Include the journal, all saved requests and every immutable publication."""
    for path in (
        storage.runtime / "State",
        storage.runtime / "Requests",
        storage.runtime / "Config",
        storage.datasets / "Published",
        storage.datasets / "Manifests",
    ):
        ordinary(path, directory=True)
    files = {}
    for source in chain(snapshot.stable_files(storage), markets):
        dataset = source.is_relative_to(storage.datasets)
        root = storage.datasets if dataset else storage.runtime
        name = "Datasets" if dataset else "Runtime"
        target = folder / name / source.relative_to(root)
        _copy(source, target)
        checksum = file_digest(source)
        if source in markets and (checksum != markets[source] or file_digest(target) != checksum):
            raise ValueError("Market file changed during backup")
        files[target.relative_to(folder).as_posix()] = checksum
    publications = {
        "Datasets/" + path.relative_to(storage.datasets).as_posix()
        for path in _tree(storage.datasets / "Published")
    }
    if publications != {name for name in files if name.startswith("Datasets/Published/")}:
        raise ValueError("Unrecognized or missing immutable publication")
    return files


def seal(folder: Path, record: dict) -> None:
    """Protect the inventory and credentials with Windows user-scoped Data Protection."""
    payload = json.dumps(record, sort_keys=True, separators=(",", ":")).encode()
    blob = win32crypt.CryptProtectData(
        hashlib.sha256(payload).digest() + payload, _LABEL, None, None, None, 1
    )
    with (folder / _SEAL).open("xb") as out:
        out.write(blob)
        out.flush()
        os.fsync(out.fileno())


def verified(folder: Path, identity: str) -> dict:
    """Authenticate the selected set and reject missing, extra or changed files before use."""
    ordinary(folder, directory=True)
    marker = folder / _SEAL
    ordinary(marker)
    try:
        label, data = win32crypt.CryptUnprotectData(marker.read_bytes(), None, None, None, 1)
    except pywintypes.error as exc:
        raise ValueError("Cannot verify protected backup metadata") from exc
    if label != _LABEL or hashlib.sha256(data[32:]).digest() != data[:32]:
        raise ValueError("Invalid protected backup metadata")
    record = json.loads(data[32:])
    if record["id"] != identity:
        raise ValueError("Wrong backup identity")
    actual = {
        path.relative_to(folder).as_posix(): file_digest(path)
        for path in _tree(folder)
        if path != marker
    }
    if actual != record["files"] | record["tables"]:
        raise ValueError("Incomplete or changed backup")
    return record


def install(folder: Path, record: dict, target: Storage) -> None:
    """Copy only verified inventory entries and recheck destination bytes."""
    for name, digest in record["files"].items():
        kind, relative = name.split("/", 1)
        root = {"Runtime": target.runtime, "Datasets": target.datasets}[kind]
        destination = root / relative
        _copy(folder / name, destination)
        if file_digest(destination) != digest:
            raise ValueError("Restored file differs from verified inventory")
        if kind == "Datasets":
            destination.chmod(stat.S_IREAD)
