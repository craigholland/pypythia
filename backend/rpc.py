"""Legacy host imports. Providers use the generated v1 contracts."""

from backend.adapters.rpc import MAJOR, authenticate, channel, metadata, serve

__all__ = ["MAJOR", "authenticate", "channel", "metadata", "serve"]
