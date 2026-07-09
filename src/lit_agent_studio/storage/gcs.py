"""Google Cloud Storage implementation of ObjectStorage."""

from __future__ import annotations

from functools import lru_cache

from google.cloud import storage

from ..config import get_settings
from .base import StorageObject


class GCSObjectStorage:
    """ObjectStorage backed by a single GCS bucket."""

    def __init__(self, bucket_name: str, project: str | None = None) -> None:
        if not bucket_name:
            raise ValueError("GCS_BUCKET is not configured")
        self._client = storage.Client(project=project or None)
        self._bucket_name = bucket_name
        self._bucket = self._client.bucket(bucket_name)

    def put_bytes(self, key: str, data: bytes, content_type: str) -> StorageObject:
        blob = self._bucket.blob(key)
        blob.upload_from_string(data, content_type=content_type)
        return StorageObject(uri=self.uri_for(key), key=key)

    def get_bytes(self, key: str) -> bytes:
        return self._bucket.blob(key).download_as_bytes()

    def exists(self, key: str) -> bool:
        return self._bucket.blob(key).exists()

    def list_keys(self, prefix: str) -> list[str]:
        return [b.name for b in self._client.list_blobs(self._bucket_name, prefix=prefix)]

    def uri_for(self, key: str) -> str:
        return f"gs://{self._bucket_name}/{key}"

    def key_from_uri(self, uri: str) -> str:
        prefix = f"gs://{self._bucket_name}/"
        if not uri.startswith(prefix):
            raise ValueError(f"URI {uri!r} is not in bucket {self._bucket_name!r}")
        return uri[len(prefix) :]


@lru_cache(maxsize=1)
def get_storage() -> GCSObjectStorage:
    """Return a cached GCS storage client from settings."""
    settings = get_settings()
    return GCSObjectStorage(settings.gcs_bucket, project=settings.gcp_project_id or None)
