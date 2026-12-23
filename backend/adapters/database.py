"""Create a disposable loopback-only data cluster. Never adopt an existing cluster."""

import argparse
import datetime as dt
import ipaddress
import os
import secrets
import socket
import subprocess
from pathlib import Path

from backend.adapters.paths import Storage, credential, log
from backend.adapters.runtime import read, write
from backend.market_data import fixture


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


def tls_identity() -> tuple[bytes, bytes]:
    """Generate a fresh loopback signing key and self-signed certificate as PEM bytes."""
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives import serialization as ser
    from cryptography.hazmat.primitives.asymmetric import rsa

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, "PyPythia development")])
    now = dt.datetime.now(dt.UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - dt.timedelta(minutes=2))
        .not_valid_after(now + dt.timedelta(days=14))
        .add_extension(
            x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]),
            critical=False,
        )
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .sign(key, hashes.SHA256())
    )
    return (
        key.private_bytes(ser.Encoding.PEM, ser.PrivateFormat.PKCS8, ser.NoEncryption()),
        cert.public_bytes(ser.Encoding.PEM),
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


def provision(storage: Storage):
    """Initialize fresh protected roots, bootstrap PostgreSQL and select the first fixture."""
    directory = Path(os.environ["PYPYTHIA_PGBIN"]).resolve(strict=True)
    storage.initialize(protect)
    credentials()
    cluster_id = secrets.token_hex(16)
    with socket.socket() as a, socket.socket() as b, socket.socket() as c:
        for sock in [a, b, c]:
            sock.bind(("127.0.0.1", 0))
        db, api, ext = [sock.getsockname()[1] for sock in [a, b, c]]
    write(
        "settings.json",
        {
            "bin": str(directory),
            "roots": storage.settings(),
            "cluster_id": cluster_id,
            "port": api,
            "pgport": db,
            "extport": ext,
            "workers": 1,
        },
    )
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
    version = fixture.publish(storage.datasets)
    activate(storage, version)
    pgctl("start")
    try:
        setup_database(db)
    except BaseException:
        pgctl("stop")
        raise
    print(version)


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
            psycopg.sql.SQL("CREATE ROLE pythia LOGIN PASSWORD {}").format(
                psycopg.sql.Literal(credential("db.password").read_text())
            )
        )
        conn.execute("CREATE DATABASE research OWNER pythia")
    from backend.adapters.runtime import connection

    with connection() as conn:
        conn.execute(Path(__file__).with_name("schema.sql").read_text())
        print(conn.execute("SELECT version()").fetchone())


def activate(storage: Storage, version: str):
    """Verify immutable content before saving the version for the next backend launch."""
    fixture.resolve(storage.datasets, version)
    write("active.json", {"version": version})


def upgrade():
    """Preserve existing client receipts when upgrading the diagnostic ledger."""
    from backend.adapters.runtime import connection

    # Older gateways required a nonempty reference and desktop calls had none.
    # Never assign an old provider row to a newly installed operator identity.
    with connection() as db, db.transaction():
        db.execute(
            "ALTER TABLE diagnostics ADD COLUMN IF NOT EXISTS input_ref bytea NOT NULL DEFAULT '', "
            "ADD COLUMN IF NOT EXISTS caller_scope text, ADD COLUMN IF NOT EXISTS provider_id text"
        )
        db.execute(
            "UPDATE diagnostics SET caller_scope = CASE WHEN octet_length(input_ref)=0 "
            "THEN 'desktop' ELSE 'unverified' END WHERE caller_scope IS NULL"
        )
        db.execute("ALTER TABLE diagnostics ALTER COLUMN caller_scope SET NOT NULL")


def main():
    """Apply numerical limits before executing the requested storage maintenance command."""
    from backend.adapters.runtime import limit_threads

    limit_threads()
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    init = commands.add_parser("init")
    init.add_argument("--postgresql", type=Path)
    init.add_argument("--datasets", type=Path)
    commands.add_parser("start")
    commands.add_parser("stop")
    commands.add_parser("upgrade")
    commands.add_parser("publish").add_argument("--offset", type=int, required=True)
    commands.add_parser("activate").add_argument("version")
    args = parser.parse_args()
    try:
        if args.action == "init":
            provision(Storage.new(args.postgresql, args.datasets))
        elif args.action in {"start", "stop"}:
            pgctl(args.action)
        elif args.action == "upgrade":
            upgrade()
            print("Diagnostic ledger is up to date.")
        else:
            storage = Storage.configured(read("settings.json"))
            if args.action == "publish":
                print(fixture.publish(storage.datasets, args.offset))
            else:
                activate(storage, args.version)
                print("Selected for the next backend start.")
    except (OSError, ValueError, KeyError) as exc:
        parser.error(str(exc))
