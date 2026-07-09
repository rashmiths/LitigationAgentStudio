"""Move NormalizedDocs bulk text between Postgres (metadata) and GCS (text).

The Postgres artifact keeps the page map (offsets) + metadata; the actual text
lives in one GCS blob per document. This keeps DB rows small so a 10K-page doc
scales in object storage instead of a giant JSONB row.
"""

from __future__ import annotations

import uuid

from ...storage import keys
from ...storage.base import ObjectStorage
from .schemas import NormalizedDocs


def write_full_text(
    storage: ObjectStorage,
    case_id: uuid.UUID,
    source_file_id: uuid.UUID,
    full_text: str,
) -> str:
    """Persist the assembled clean text as a GCS blob; return its URI."""
    key = keys.normalized_text_key(case_id, source_file_id)
    obj = storage.put_bytes(
        key, full_text.encode("utf-8"), content_type="text/plain; charset=utf-8"
    )
    return obj.uri


def hydrate(doc: NormalizedDocs, storage: ObjectStorage) -> NormalizedDocs:
    """Refill `full_text` + each `PageText.text` from the GCS blob, in place.

    No-op if the doc already has inline text (old artifacts) or no blob pointer.
    Page text is recovered by slicing the blob with each page's char offsets.
    """
    if not doc.text_blob_uri or doc.full_text:
        return doc
    text = storage.get_bytes(storage.key_from_uri(doc.text_blob_uri)).decode("utf-8")
    doc.full_text = text
    for page in doc.pages:
        page.text = text[page.char_start : page.char_end]
    return doc
