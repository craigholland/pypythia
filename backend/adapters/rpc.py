"""Shared loopback transport for the application and optional v1 providers."""

import secrets
from concurrent.futures import ThreadPoolExecutor

import grpc

from .paths import credential

MAJOR = 1


def metadata(scope: str = "token"):
    return (("authorization", credential(scope).read_text()),)


def authenticate(context, scope: str = "token"):
    supplied = dict(context.invocation_metadata()).get("authorization", "")
    if not secrets.compare_digest(supplied.encode(), credential(scope).read_bytes()):
        context.abort(grpc.StatusCode.UNAUTHENTICATED, "Invalid token")


def channel(port: int):
    return grpc.secure_channel(
        f"127.0.0.1:{port}",
        grpc.ssl_channel_credentials(credential("tls.pem").read_bytes()),
        options=(("grpc.enable_retries", 0),),
    )


def serve(handler, register, port: int):
    server = grpc.server(ThreadPoolExecutor(max_workers=4), options=(("grpc.so_reuseport", 0),))
    register(handler, server)
    creds = grpc.ssl_server_credentials(
        [(credential("tls.key").read_bytes(), credential("tls.pem").read_bytes())]
    )
    server.add_secure_port(f"127.0.0.1:{port}", creds)
    server.start()
    return server
