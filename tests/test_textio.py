"""Hybrid text storage: bulk text in GCS, page map in the artifact."""

from __future__ import annotations

from lit_agent_studio.agents.normalizer.schemas import (
    ExtractionMethod,
    FileType,
    NormalizedDocs,
    PageText,
)
from lit_agent_studio.agents.normalizer.textio import hydrate


class FakeStorage:
    """In-memory ObjectStorage for tests."""

    def __init__(self):
        self.objects = {}

    def put_bytes(self, key, data, content_type):
        self.objects[key] = data
        from lit_agent_studio.storage.base import StorageObject

        return StorageObject(uri=self.uri_for(key), key=key)

    def get_bytes(self, key):
        return self.objects[key]

    def uri_for(self, key):
        return f"gs://fake/{key}"

    def key_from_uri(self, uri):
        return uri[len("gs://fake/") :]

    def exists(self, key):
        return key in self.objects

    def list_keys(self, prefix):
        return [k for k in self.objects if k.startswith(prefix)]


def _lean_doc(storage):
    sep = "\n\n\f\n\n"
    p1, p2 = "page one text", "second page words"
    full = sep.join([p1, p2])
    key = "k/normalized_text.txt"
    obj = storage.put_bytes(key, full.encode("utf-8"), "text/plain")

    def page(n, text, start):
        return PageText(
            page_number=n, text="",  # stored lean (empty)
            char_start=start, char_end=start + len(text),
            extraction_method=ExtractionMethod.OCR, confidence=0.9,
        )

    return NormalizedDocs(
        source_file_id="00000000-0000-0000-0000-000000000000",
        original_filename="f.pdf",
        detected_file_type=FileType.PDF_SCANNED,
        full_text="",  # stored lean
        text_blob_uri=obj.uri,
        pages=[page(1, p1, 0), page(2, p2, len(p1) + len(sep))],
        quality_score=0.9,
        page_count=2,
    )


def test_hydrate_refills_full_text_and_pages():
    storage = FakeStorage()
    doc = _lean_doc(storage)
    assert doc.full_text == "" and doc.pages[0].text == ""  # lean before hydrate

    hydrate(doc, storage)

    assert doc.pages[0].text == "page one text"
    assert doc.pages[1].text == "second page words"
    # each page's text equals the slice of full_text at its offsets
    for p in doc.pages:
        assert doc.full_text[p.char_start : p.char_end] == p.text


def test_hydrate_noop_when_inline_text_present():
    # Old-style artifact: inline text, no blob pointer → hydrate does nothing.
    doc = NormalizedDocs(
        source_file_id="00000000-0000-0000-0000-000000000000",
        original_filename="f.txt",
        detected_file_type=FileType.TEXT,
        full_text="already here",
        pages=[PageText(page_number=1, text="already here", char_start=0, char_end=12,
                        extraction_method=ExtractionMethod.PARSED, confidence=1.0)],
        quality_score=1.0,
        page_count=1,
    )
    hydrate(doc, FakeStorage())  # no blob → unchanged
    assert doc.full_text == "already here"
