"""Create a disposable loopback-only data cluster. Never adopt an existing cluster."""

import os
import secrets
import socket
import subprocess
from enum import StrEnum
from pathlib import Path

from backend.adapters import schema
from backend.adapters.loopback import tls_identity
from backend.adapters.maintenance import administrator
from backend.adapters.paths import Storage, credential, log
from backend.adapters.runtime import read, write
from backend.market_data import fixture


class RecoveryNote(StrEnum):
    """Fixed operator instructions safe to display alongside a maintenance failure."""

    LOGIN = "Verify that the application login is disabled before restart."
    PHASE = "Verify that the target remains in the building phase."
    STOP = "PostgreSQL shutdown is unconfirmed. Inspect the failed installation before retrying."


def protect(root: Path):
    """Restrict a fresh root to the owning Windows user and Local System before writing secrets."""
    import ntsecuritycon
    import win32api
    import win32con
    import win32security as sec

    sid = sec.GetTokenInformation(
        sec.OpenProcessToken(win32api.GetCurrentProcess(), win32con.TOKEN_QUERY), sec.TokenUser
    )[0]
    acl = sec.ACL()
    for principal in (sid, sec.CreateWellKnownSid(sec.WinLocalSystemSid)):
        acl.AddAccessAllowedAceEx(sec.ACL_REVISION, 3, ntsecuritycon.FILE_ALL_ACCESS, principal)
    sec.SetNamedSecurityInfo(
        str(root),
        sec.SE_FILE_OBJECT,
        sec.DACL_SECURITY_INFORMATION | sec.PROTECTED_DACL_SECURITY_INFORMATION,
        None,
        None,
        acl,
        None,
    )


def credentials():
    """Install separate administrator, application and loopback credentials for a fresh runtime."""
    key, cert = tls_identity()
    credential("tls.key").write_bytes(key)
    credential("tls.pem").write_bytes(cert)
    for file in ("token", "admin.password", "db.password"):
        credential(file).write_text(secrets.token_hex(32))


def pgctl(action):
    """Start or stop the configured cluster and wait for pg_ctl to confirm completion."""
    cfg = read("settings.json")
    storage = Storage.configured(cfg)
    _control(action, storage, cfg)


def _control(action: str, storage: Storage, cfg: dict) -> None:
    """Address only the expected, marked cluster using the selected PostgreSQL tools."""
    if (storage.data / "pythia.id").read_text() != cfg["cluster_id"]:
        raise ValueError("Wrong cluster")
    exe = Path(cfg["bin"]) / "pg_ctl.exe"
    cmd: list[str | Path] = [exe, "-D", storage.data, "-w", "-t", "20"]
    if action == "start":
        cmd += ["-l", log("postgres.log")]
    elif action == "stop":
        cmd += ["-m", "fast"]
    else:
        raise ValueError(action)
    # A long-lived server must not keep the calling PowerShell pipeline open.
    with log("pgctl.log").open("ab") as output:
        subprocess.run(
            cmd + [action],
            check=True,
            stdin=subprocess.DEVNULL,
            stdout=output,
            stderr=subprocess.STDOUT,
            creationflags=subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP,
        )
    print(f"pg_ctl {action} completed. See pgctl.log and postgres.log.")


def stop_failed(storage: Storage, cfg: dict, error: BaseException) -> None:
    """Stop a partial launch using the original locations, preserving the first error."""
    try:
        if (storage.data / "postmaster.pid").exists():
            _control("stop", storage, cfg)
    except Exception:
        error.add_note(RecoveryNote.STOP)


def provision(
    storage: Storage, source: dict | None = None, *, restored: dict[str, bytes] | None = None
):
    """Initialize fresh protected roots, bootstrap PostgreSQL and select the first fixture."""
    directory = Path(os.environ["PYPYTHIA_PGBIN"]).resolve(strict=True)
    storage.initialize(protect, allow_empty=restored is not None)
    if restored is None:
        credentials()
    else:
        if source is None:
            raise ValueError("Restore requires a disabled target")
        for name in ("admin.password", "db.password", "token", "tls.pem", "tls.key"):
            with credential(name).open("xb") as file:
                file.write(restored[name])
                file.flush()
                os.fsync(file.fileno())
    cluster_id = secrets.token_hex(16)
    with socket.socket() as a, socket.socket() as b, socket.socket() as c:
        for sock in [a, b, c]:
            sock.bind(("127.0.0.1", 0))
        db, api, ext = [sock.getsockname()[1] for sock in [a, b, c]]
    configured = {
        "workers": 1,
        "runtime_id": cluster_id,
        **(source or {}),
        "database": schema.DATABASE,
        "phase": "building",
        "bin": str(directory),
        "roots": storage.settings(),
        "cluster_id": cluster_id,
        "port": api,
        "pgport": db,
        "extport": ext,
    }
    write("settings.json", configured)
    subprocess.run(
        [
            directory / "initdb.exe",
            "-D",
            storage.data,
            "--no-locale",
            "-E",
            "UTF8",
            "--auth=scram-sha-256",
            "-U",
            "pythia_admin",
            "--pwfile",
            credential("admin.password"),
        ],
        check=True,
    )
    (storage.data / "pythia.id").write_text(cluster_id)
    with (storage.data / "postgresql.conf").open("a") as f:
        f.write(
            f"\nlisten_addresses='127.0.0.1'\nport={db}\nshared_buffers='32MB'\nmax_connections=15\nfsync=on\nsynchronous_commit=on\n"
        )
    try:
        pgctl("start")
        setup_database(db)
        if source is None:
            version = fixture.publish(storage.datasets)
            activate(storage, version)
            with administrator() as conn:
                conn.execute("ALTER ROLE pythia_app LOGIN")
            write("settings.json", read("settings.json") | {"phase": "active"})
            print(version)
    except BaseException as error:
        stop_failed(storage, configured, error)
        raise
    return configured


def setup_database(db: int):
    """Use the fresh cluster administrator to create the research role, database and schema."""
    import psycopg

    with psycopg.connect(
        host="127.0.0.1",
        port=db,
        dbname="postgres",
        user="pythia_admin",
        password=credential("admin.password").read_text(),
        autocommit=True,
    ) as conn:
        conn.execute(
            psycopg.sql.SQL("CREATE ROLE pythia_app NOLOGIN PASSWORD {}").format(
                psycopg.sql.Literal(credential("db.password").read_text())
            )
        )
        conn.execute("CREATE DATABASE research_v2")
    with administrator() as conn:
        schema.install(conn)


def activate(storage: Storage, version: str):
    """Verify immutable content before saving the version for the next backend launch."""
    fixture.resolve(storage.datasets, version)
    write("active.json", {"version": version})
