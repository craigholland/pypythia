"""Legacy host imports. Providers use the generated v1 contracts."""

from pathlib import Path

from backend.adapters.runtime import HERE, connection, event, read, write
from backend.adapters.runtime import __getattr__ as __getattr__

HOME: Path  # Resolved by __getattr__ only when requested.

__all__ = ["HERE", "HOME", "connection", "event", "read", "write"]
