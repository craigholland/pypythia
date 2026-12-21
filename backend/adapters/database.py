"""Create a disposable loopback-only data cluster. Never adopt an existing cluster."""

import datetime as dt
import ipaddress
import os
import secrets
import socket
import subprocess
import sys
from pathlib import Path

from .runtime import HERE, HOME, read, write


def protect():
    if (
        HOME.exists()
        or (HOME / ".git").exists()
        or HERE in HOME.parents
        or any((p / ".git").exists() for p in HOME.parents)
    ):
        raise SystemExit("Choose a new PYPYTHIA_HOME outside Git")
    HOME.mkdir(parents=True)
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
        str(HOME),
        sec.SE_FILE_OBJECT,
        sec.DACL_SECURITY_INFORMATION | sec.PROTECTED_DACL_SECURITY_INFORMATION,
        None,
        None,
        acl,
        None,
    )


def credentials():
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
    (HOME / "tls.key").write_bytes(
        key.private_bytes(ser.Encoding.PEM, ser.PrivateFormat.PKCS8, ser.NoEncryption())
    )
    (HOME / "tls.pem").write_bytes(cert.public_bytes(ser.Encoding.PEM))
    for file in ("token", "provider.token", "admin.password", "db.password"):
        (HOME / file).write_text(secrets.token_hex(32))


def pgctl(action):
    cfg = read("settings.json")
    if cfg["home"] != str(HOME):
        raise SystemExit("Wrong cluster")
    exe = Path(cfg["bin"]) / "pg_ctl.exe"
    cmd: list[str | Path] = [exe, "-D", HOME / "data", "-w", "-t", "20"]
    if action == "start":
        cmd += ["-l", HOME / "postgres.log"]
    elif action == "stop":
        cmd += ["-m", "fast"]
    else:
        raise ValueError(action)
    # A long-lived server must not keep the calling PowerShell pipeline open.
    with (HOME / "pgctl.log").open("ab") as log:
        subprocess.run(
            cmd + [action],
            check=True,
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=subprocess.STDOUT,
            creationflags=subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP,
        )
    print(f"pg_ctl {action} completed. See pgctl.log and postgres.log.")


def provision():
    import psycopg

    directory = Path(os.environ["PYPYTHIA_PGBIN"]).resolve(strict=True)
    protect()
    credentials()
    with socket.socket() as a, socket.socket() as b, socket.socket() as c:
        for sock in [a, b, c]:
            sock.bind(("127.0.0.1", 0))
        db, api, ext = [sock.getsockname()[1] for sock in [a, b, c]]
    write(
        "settings.json",
        {
            "bin": str(directory),
            "home": str(HOME),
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
            HOME / "data",
            "--no-locale",
            "-E",
            "UTF8",
            "--auth=scram-sha-256",
            "-U",
            "pythia_admin",
            "--pwfile",
            HOME / "admin.password",
        ],
        check=True,
    )
    with (HOME / "data" / "postgresql.conf").open("a") as f:
        f.write(
            f"\nlisten_addresses='127.0.0.1'\nport={db}\nshared_buffers='32MB'\nmax_connections=15\nfsync=on\nsynchronous_commit=on\n"
        )
    pgctl("start")
    with psycopg.connect(
        host="127.0.0.1",
        port=db,
        dbname="postgres",
        user="pythia_admin",
        password=(HOME / "admin.password").read_text(),
        autocommit=True,
    ) as conn:
        conn.execute(
            psycopg.sql.SQL("CREATE ROLE pythia LOGIN PASSWORD {}").format(
                psycopg.sql.Literal((HOME / "db.password").read_text())
            )
        )
        conn.execute("CREATE DATABASE research OWNER pythia")
    from .runtime import connection

    with connection() as conn:
        conn.execute(Path(__file__).with_name("schema.sql").read_text())
        print(conn.execute("SELECT version()").fetchone())
    from ..market_data.fixture import publish

    print(publish(HOME))


def main():
    if len(sys.argv) != 2 or sys.argv[1] not in {"init", "start", "stop"}:
        raise SystemExit("Usage: python -m backend.database init|start|stop")
    if sys.argv[1] == "init":
        provision()
    else:
        pgctl(sys.argv[1])
