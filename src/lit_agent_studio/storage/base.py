"""Storage interface so the rest of the system never imports a cloud SDK directly.

Keeping agents behind this Protocol means we can swap GCS for a local/in-memory
backend in tests without touching agent code.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol, runtime_checkable


@dataclass(frozen=True)
class StorageObject:
    """A handle to a stored object."""

    uri: str  # canonical URI, e.g. gs://bucket/key
    key: str  # key/path within the bucket


@runtime_checkable
class ObjectStorage(Protocol):
    """Minimal object-storage contract used across the studio."""

    def put_bytes(self, key: str, data: bytes, content_type: str) -> StorageObject:
        """Write bytes at `key` and return a handle."""
        ...

    def get_bytes(self, key: str) -> bytes:
        """Read the bytes stored at `key`."""
        ...

    def exists(self, key: str) -> bool:
        """Return whether an object exists at `key`."""
        ...

    def list_keys(self, prefix: str) -> list[str]:
        """Return all object keys under `prefix` (used for resume scans)."""
        ...

    def uri_for(self, key: str) -> str:
        """Return the canonical URI for `key`."""
        ...

    def key_from_uri(self, uri: str) -> str:
        """Extract the object key from a canonical URI."""
        ...
