"""Ingestion helpers: create cases and register uploaded files.

Uploading a file means: write the raw bytes to object storage and create a
``SourceFile`` row in state ``uploaded``. The Normalizer then picks it up.
"""

from __future__ import annotations

import hashlib
import mimetypes
import os
import uuid
from dataclasses import dataclass

from .db.models import Case, SourceFile
from .db.session import session_scope
from .storage import get_storage, keys


@dataclass
class IngestedFile:
    source_file_id: uuid.UUID
    storage_uri: str
    content_sha256: str
    case_id: uuid.UUID


def create_case(name: str) -> uuid.UUID:
    with session_scope() as session:
        case = Case(name=name)
        session.add(case)
        session.flush()
        return case.id


def add_file(case_id: uuid.UUID, file_path: str) -> IngestedFile:
    """Upload one local file into a case."""
    with open(file_path, "rb") as fh:
        data = fh.read()

    filename = os.path.basename(file_path)
    sha = hashlib.sha256(data).hexdigest()
    declared_mime = mimetypes.guess_type(filename)[0]

    storage = get_storage()
    with session_scope() as session:
        sf = SourceFile(
            case_id=case_id,
            original_filename=filename,
            declared_mime_type=declared_mime,
            size_bytes=len(data),
            content_sha256=sha,
            storage_uri="",  # set after we know the id
            status="uploaded",
        )
        session.add(sf)
        session.flush()

        key = keys.raw_key(case_id, sf.id, filename)
        obj = storage.put_bytes(key, data, content_type=declared_mime or "application/octet-stream")
        sf.storage_uri = obj.uri

        return IngestedFile(
            source_file_id=sf.id, storage_uri=obj.uri, content_sha256=sha, case_id=case_id
        )


def register_gcs_object(object_key: str) -> IngestedFile:
    """Register a SourceFile for a file ALREADY uploaded to GCS (Eventarc flow).

    Expects the canonical raw-key layout
    ``<prefix>/<case_id>/raw/<file_id>/<filename>`` (so case + file ids are
    encoded in the path). Idempotent: if the SourceFile row already exists it is
    returned unchanged. This is what the GCS-upload trigger calls before the
    pipeline runs.
    """
    from .config import get_settings

    prefix = get_settings().gcs_prefix.strip("/")
    parts = object_key.strip("/").split("/")
    # prefix / case_id / "raw" / file_id / filename...
    if len(parts) < 5 or parts[0] != prefix or parts[2] != "raw":
        raise ValueError(
            f"object key {object_key!r} is not a raw upload "
            f"(expected {prefix}/<case>/raw/<file>/<name>)"
        )
    case_id = uuid.UUID(parts[1])
    file_id = uuid.UUID(parts[3])
    filename = "/".join(parts[4:])

    storage = get_storage()
    with session_scope() as session:
        existing = session.get(SourceFile, file_id)
        if existing is not None:
            return IngestedFile(
                source_file_id=existing.id,
                storage_uri=existing.storage_uri,
                content_sha256=existing.content_sha256,
                case_id=existing.case_id,
            )

        data = storage.get_bytes(object_key)
        sha = hashlib.sha256(data).hexdigest()
        sf = SourceFile(
            id=file_id,
            case_id=case_id,
            original_filename=filename,
            declared_mime_type=mimetypes.guess_type(filename)[0],
            size_bytes=len(data),
            content_sha256=sha,
            storage_uri=storage.uri_for(object_key),
            status="uploaded",
        )
        session.add(sf)
        session.flush()
        return IngestedFile(
            source_file_id=sf.id, storage_uri=sf.storage_uri, content_sha256=sha,
            case_id=case_id,
        )
