"""Shared loopback transport for the application and optional v1 providers."""

import secrets
from concurrent.futures import ThreadPoolExecutor

import grpc

from backend.adapters.paths import credential

MAJOR = 1


def metadata(scope: str = "token"):
    """Load the local credential as one authorization header for a loopback request."""
    return (("authorization", credential(scope).read_text()),)


def require_metadata(
    context, key: str, expected: bytes, code, reason="Invalid call credentials or identity"
):
    """Abort unless exactly one header matches the expected nonempty value."""
    values = [value for name, value in context.invocation_metadata() if name == key]
    if len(values) != 1 or not expected or not secrets.compare_digest(values[0].encode(), expected):
        context.abort(code, reason)


def authenticate(context, scope: str = "token"):
    """Require the credential for this RPC surface before consulting any host state."""
    require_metadata(
        context, "authorization", credential(scope).read_bytes(), grpc.StatusCode.UNAUTHENTICATED
    )


def channel(port: int, certificate: bytes | None = None):
    """Connect to the pinned loopback certificate with automatic RPC retries disabled."""
    return grpc.secure_channel(
        f"127.0.0.1:{port}",
        grpc.ssl_channel_credentials(
            certificate if certificate is not None else credential("tls.pem").read_bytes()
        ),
        options=(("grpc.enable_retries", 0),),
    )


def serve(handler, register, port: int):
    """Register handlers and start a TLS listener with spare capacity for health and control."""
    # Seven possible worker processes, one matching retry each, plus health and control.
    server = grpc.server(ThreadPoolExecutor(max_workers=16), options=(("grpc.so_reuseport", 0),))
    register(handler, server)
    creds = grpc.ssl_server_credentials(
        [(credential("tls.key").read_bytes(), credential("tls.pem").read_bytes())]
    )
    server.add_secure_port(f"127.0.0.1:{port}", creds)
    server.start()
    return server
