"""Object storage abstraction: raw uploads and rendered page images."""

from .base import ObjectStorage, StorageObject
from .gcs import GCSObjectStorage, get_storage

__all__ = ["GCSObjectStorage", "ObjectStorage", "StorageObject", "get_storage"]
