"""file_read tool — pull raw bytes for a stored object out of object storage."""

from __future__ import annotations

from dataclasses import dataclass

from ...storage.base import ObjectStorage
from .base import Tool, ToolError


@dataclass
class FileReadRequest:
    """Read by object key (preferred) or by full URI."""

    key: str | None = None
    uri: str | None = None


@dataclass
class FileReadResult:
    key: str
    data: bytes
    size_bytes: int


class FileReadTool(Tool[FileReadRequest, FileReadResult]):
    """Reads bytes from the configured object storage."""

    name = "file_read"

    def __init__(self, storage: ObjectStorage) -> None:
        self._storage = storage

    def run(self, request: FileReadRequest) -> FileReadResult:
        key = request.key
        if key is None and request.uri is not None:
            key = self._storage.key_from_uri(request.uri)
        if not key:
            raise ToolError("file_read requires either `key` or `uri`")
        try:
            data = self._storage.get_bytes(key)
        except Exception as exc:  # noqa: BLE001
            raise ToolError(f"failed to read {key!r}: {exc}") from exc
        return FileReadResult(key=key, data=data, size_bytes=len(data))
