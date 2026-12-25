"""Rotate the pinned loopback identity under exclusive lifecycle ownership."""

import datetime as dt
import ipaddress
import os
import time
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import serialization as ser
from cryptography.hazmat.primitives.asymmetric import rsa

from backend.adapters.paths import credential

RENEW_BEFORE = dt.timedelta(days=2)


def tls_identity(now: dt.datetime | None = None) -> tuple[bytes, bytes]:
    """Generate a fresh loopback signing key and self-signed certificate as PEM bytes."""
    from cryptography.hazmat.primitives import hashes

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, "PyPythia development")])
    now = now or dt.datetime.now(dt.UTC)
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


def _certificate(path: Path) -> x509.Certificate:
    """Require one self-signed end entity for the loopback address."""
    (cert,) = x509.load_pem_x509_certificates(path.read_bytes())
    cert.verify_directly_issued_by(cert)
    names = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    if (
        names.get_values_for_type(x509.IPAddress) != [ipaddress.ip_address("127.0.0.1")]
        or cert.extensions.get_extension_for_class(x509.BasicConstraints).value.ca
    ):
        raise ValueError("Unexpected loopback certificate")
    return cert


def _matches(path: Path, cert: x509.Certificate) -> bool:
    """Compare public keys without publishing or returning private material."""
    key = ser.load_pem_private_key(path.read_bytes(), password=None)
    return isinstance(key, rsa.RSAPrivateKey) and key.public_key() == cert.public_key()


def verify_pair(directory: Path) -> None:
    """Check the selected backup identity without renewing or rewriting it."""
    if not _matches(directory / "tls.key", _certificate(directory / "tls.pem")):
        raise ValueError("No matching loopback key")


def _stage(path: Path, data: bytes) -> None:
    """Flush a candidate in the protected credential directory before selection."""
    # Never reuse a leftover file's permissions or write through an old link.
    path.unlink(missing_ok=True)
    with path.open("xb") as output:
        output.write(data)
        output.flush()
        os.fsync(output.fileno())


def _replace(source: Path, destination: Path) -> None:
    """Retry brief Windows sharing conflicts with native clients reading the pin."""
    for attempt in range(51):
        try:
            source.replace(destination)
            return
        except PermissionError:
            if attempt == 50:
                raise
            time.sleep(0.01)


def prepare(now: dt.datetime) -> dt.datetime:
    """Recover or renew with both locks held and return the next UTC renewal deadline.

    Replacing tls.pem commits the selection. Before that point tls.key still
    matches. Afterwards tls.next.key is the only possible unfinished promotion.
    No server may start until the selected key is in its conventional location.
    """
    pin, key = credential("tls.pem"), credential("tls.key")
    staged_pin, staged_key = credential("tls.next.pem"), credential("tls.next.key")
    current = _certificate(pin)
    if not _matches(key, current):
        if not staged_key.exists() or not _matches(staged_key, current):
            raise ValueError("No matching loopback key")
        _replace(staged_key, key)
    if now < current.not_valid_before_utc:
        raise ValueError("Loopback certificate is not yet valid")
    deadline = current.not_valid_after_utc - RENEW_BEFORE
    if now < deadline:
        staged_pin.unlink(missing_ok=True)
        staged_key.unlink(missing_ok=True)
        return deadline

    private, public = tls_identity(now)
    _stage(staged_key, private)
    _stage(staged_pin, public)
    proposed = _certificate(staged_pin)
    if (
        not _matches(staged_key, proposed)
        or proposed.public_key() == current.public_key()
        or now < proposed.not_valid_before_utc
        or now >= proposed.not_valid_after_utc - RENEW_BEFORE
    ):
        raise ValueError("Invalid replacement loopback identity")
    _replace(staged_pin, pin)
    _replace(staged_key, key)
    return proposed.not_valid_after_utc - RENEW_BEFORE
