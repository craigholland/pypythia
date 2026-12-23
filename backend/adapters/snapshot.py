"""Read and verify the durable subset of a quiescent synthetic 0.3.0 installation."""

import hashlib
import json
import re
import shutil
import sqlite3
import stat
from contextlib import closing
from pathlib import Path
from uuid import UUID

from backend.adapters.maintenance import load
from backend.adapters.paths import Storage
from backend.market_data import fixture

# Order by immutable identity and name every column, independent of physical column order.
COLUMNS = (
    "submission_id,dataset,executor,input_ref,caller_scope,provider_id,"
    "row_count,checksum,worker_pid,committed_at"
)
EXPORT = (
    f"COPY (SELECT {COLUMNS} FROM diagnostics ORDER BY submission_id) TO STDOUT (FORMAT BINARY)"
)
IMPORT = f"COPY diagnostics ({COLUMNS}) FROM STDIN (FORMAT BINARY)"


def copy_rows(old, new):
    """Stream the original typed receipt values without reissuing any request."""
    with old.cursor().copy(EXPORT) as source, new.cursor().copy(IMPORT) as target:
        for block in source:
            target.write(block)


def request_fields(pairs):
    """Require the three unique string fields accepted by the native client."""
    saved = dict(pairs)
    if (
        len(pairs) != 3
        or set(saved) != {"submission_id", "dataset", "executor"}
        or not all(isinstance(v, str) for v in saved.values())
    ):
        raise ValueError("Invalid saved request fields")
    return saved


def request_status(db, path: Path, versions: set[str], seen: dict) -> str:
    """Match the original ID and desktop inputs before deciding whether retry is possible."""
    saved = json.loads(path.read_bytes().decode("utf8"), object_pairs_hook=request_fields)
    if not isinstance(saved, dict):
        raise ValueError("Invalid saved request")
    key = saved["submission_id"]
    if seen.setdefault(key, saved) != saved:
        raise ValueError("Conflicting saved requests for the same submission ID")
    if (
        str(UUID(key)) != key
        or saved["dataset"] not in versions
        or not re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9_.-]{0,127}", saved["executor"])
    ):
        raise ValueError("Invalid saved request")
    row = db.execute(
        "SELECT dataset,executor,caller_scope,provider_id,input_ref FROM diagnostics WHERE submission_id=%s",
        (key,),
    ).fetchone()
    if row is None:
        return "pending"
    if row != (saved["dataset"], saved["executor"], "desktop", None, b""):
        raise ValueError("Saved request conflicts with receipt ownership or inputs")
    return "committed"


def stable_files(storage: Storage):
    """Yield durable files only. Reject a hot journal or ambiguous publication."""
    state = storage.runtime / "State"
    journal = state / "events.sqlite3"
    if any(state.glob("events.sqlite3-*")):
        raise ValueError("Close all journal users before staging")
    if journal.exists():
        with closing(sqlite3.connect(journal.as_uri() + "?mode=ro", uri=True)) as db:
            if db.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
                raise ValueError("Inspect the stopped journal before migration")
        yield journal
    if (state / "history-incomplete").exists():
        yield state / "history-incomplete"
    yield storage.runtime / "Config/active.json"
    for request in sorted((storage.runtime / "Requests").iterdir()):
        if not re.fullmatch(r"request-[A-Za-z0-9_-]{1,60}\.json", request.name):
            raise ValueError("Inspect unfinished request files before staging")
        yield request
    for manifest in sorted((storage.datasets / "Manifests").iterdir()):
        version = manifest.stem
        if manifest.suffix != ".json":
            raise ValueError("Unexpected manifest")
        data = fixture.resolve(storage.datasets, version)
        yield data
        yield manifest


def inventory(storage: Storage, db, destination: Storage | None = None):
    """Hash receipts and files and reconcile all requests, optionally copying each file once."""
    digest = hashlib.sha256()
    with db.cursor().copy(EXPORT) as rows:
        for block in rows:
            digest.update(block)
    versions = set()
    requests = []
    for path in stable_files(storage):
        if path.resolve() != path or not path.is_file() or path.stat().st_nlink != 1:
            raise ValueError("Expected an ordinary file in the selected installation")
        dataset = path.is_relative_to(storage.datasets)
        relative = path.relative_to(storage.datasets if dataset else storage.runtime)
        if dataset and path.suffix == ".json":
            versions.add(path.stem)
        if relative.parts[0] == "Requests":
            requests.append(path)
        digest.update(relative.as_posix().encode() + b"\0")
        with path.open("rb") as source:
            digest.update(hashlib.file_digest(source, "sha256").digest())
        if destination:
            target = (destination.datasets if dataset else destination.runtime) / relative
            target.parent.mkdir(exist_ok=True)
            with path.open("rb") as source, target.open("xb") as output:
                shutil.copyfileobj(source, output)
            if dataset:
                target.chmod(stat.S_IREAD)
    active = load(storage.runtime / "Config/active.json")["version"]
    required = {row[0] for row in db.execute("SELECT DISTINCT dataset FROM diagnostics")}
    if not required.union({active}) <= versions:
        raise ValueError("Missing referenced dataset")
    seen: dict = {}
    return {
        "digest": digest.hexdigest(),
        "state": stopped_state(storage.runtime),
        "requests": {path.name: request_status(db, path, versions, seen) for path in requests},
    }


def preferences(settings: dict):
    """Keep durable configuration and rebuild all installation-specific locators and credentials."""
    generated = {"bin", "roots", "pgport", "port", "extport", "cluster_id", "database", "phase"}
    saved = {key: value for key, value in settings.items() if key not in generated}
    saved.setdefault("runtime_id", settings["cluster_id"])
    return saved


def stopped_state(root: Path) -> dict:
    """Retain unacknowledged observations for replay without reviving a stale supervisor."""
    from backend.adapters.lifecycle import Recorder
    from backend.domain.history import Transition

    file = root / "State/state.json"
    previous = load(file) if file.exists() else {"state": "new"}
    pending = previous.get("pending_transitions", [])
    if previous.get("state") not in {"stopped", "new"} or not isinstance(pending, list):
        raise ValueError("Expected stopped supervisor state and a replay queue")
    if "transition" in previous:
        latest = previous["transition"]
        if (
            not isinstance(latest, dict)
            or latest.get("kind") != "backend_stopped"
            or latest.get("launch") != previous.get("launch")
            or previous["state"] != "stopped"
        ):
            raise ValueError("Invalid stop confirmation")
        pending = [*pending, latest]
    if len(pending) > Recorder.MAX_PENDING:
        raise ValueError("Reconcile the full history queue on the original before staging")
    try:
        for raw in pending:
            item = Transition(**raw)
            if item.kind not in Recorder.KINDS.values():
                raise ValueError("Unexpected supervisor confirmation")
    except TypeError as exc:
        raise ValueError("Invalid supervisor confirmation") from exc
    result: dict = {"state": "stopped"}
    if pending:
        result["pending_transitions"] = pending
    if previous.get("history_incomplete") is True:
        result["history_incomplete"] = True
    return result


def installation_digest(target: Storage, settings: dict) -> str:
    """Detect changed target settings or missing and replaced credentials before fencing."""
    digest = hashlib.sha256(json.dumps(settings, sort_keys=True).encode())
    for name in ("token", "admin.password", "db.password", "tls.pem", "tls.key"):
        path = target.runtime / "Credentials" / name
        if path.resolve() != path or not path.is_file() or path.stat().st_nlink != 1:
            raise ValueError("Expected a local installation credential")
        digest.update(hashlib.sha256(path.read_bytes()).digest())
    return digest.hexdigest()
