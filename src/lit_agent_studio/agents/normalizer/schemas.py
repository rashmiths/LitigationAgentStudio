"""Typed schema for the ``NormalizedDocs`` artifact."""

from __future__ import annotations

import enum
from typing import Optional

from pydantic import AliasChoices, BaseModel, Field

from ...artifacts.base import ArtifactModel


class FileType(str, enum.Enum):
    """Detected file type. Open enough to add varieties without breaking agents."""

    PDF_DIGITAL = "pdf_digital"  # PDF with an embedded text layer
    PDF_SCANNED = "pdf_scanned"  # PDF that is images of pages (needs OCR)
    PDF_MIXED = "pdf_mixed"  # some pages digital, some scanned
    IMAGE = "image"  # standalone jpg/png/tiff of a document
    EMAIL = "email"  # .eml / .msg
    DOCX = "docx"
    XLSX = "xlsx"
    PPTX = "pptx"
    TEXT = "text"  # plain text / markdown
    ZIP = "zip"  # archive container — unpacked into its entries
    UNKNOWN = "unknown"  # unsupported — surfaced to the user as "convert to PDF"


class ExtractionMethod(str, enum.Enum):
    """How a page's text was obtained — drives confidence propagation.

    Text read directly from a document is high-confidence; OCR text carries the
    engine's confidence. Downstream agents read this to know how much to trust a
    span. (Design rule #1: two-mode reconstruction + confidence propagation.)
    """

    NATIVE_TEXT = "native_text"  # embedded PDF text layer — direct read
    PARSED = "parsed"  # structured parse (docx/xlsx/pptx/email) — direct read
    OCR = "ocr"  # OCR first pass
    OCR_RETRY = "ocr_retry"  # OCR second, higher-effort pass
    LLM_VISION = "llm_vision"  # escalated to an LLM vision model (OCR too weak)
    EMPTY = "empty"  # no text recoverable from this page


class LanguageShare(BaseModel):
    """A detected language and its share of the page/document text."""

    language: str  # BCP-47 code, e.g. "en", "hi", "kn"
    share: float = Field(ge=0.0, le=1.0)


class OutlineEntry(BaseModel):
    """A PDF bookmark / table-of-contents entry, captured at normalize time.

    Downstream Annexurization uses top-level (``level == 0``) entries as its
    strongest boundary signal — so we read the PDF outline once here (the file is
    already open during extraction) instead of re-fetching the PDF later.
    ``page_number`` is the GLOBAL 1-based page within this NormalizedDocs.
    """

    title: str
    level: int  # 0 = top-level bookmark
    page_number: int = Field(ge=1)
    origin: str = "primary"


class PageText(BaseModel):
    """Clean text for one page, with everything needed to trace it back."""

    page_number: int = Field(ge=1)  # 1-based, sequential within this NormalizedDocs

    text: str

    # Page map: character offsets of this page's text within `NormalizedDocs.full_text`.
    char_start: int = Field(ge=0)
    char_end: int = Field(ge=0)

    extraction_method: ExtractionMethod
    # 0..1 confidence in the text of this page. Native/parsed text ~1.0; OCR varies.
    confidence: float = Field(ge=0.0, le=1.0)

    # Where this page actually came from — important for emails/attachments where
    # one NormalizedDocs aggregates a body plus several attachments.
    origin: str = "primary"  # e.g. "primary", "email_body", "attachment:invoice.pdf"
    source_page_in_origin: Optional[int] = None  # page index within that origin

    languages: list[LanguageShare] = Field(default_factory=list)
    word_count: int = 0

    # Whether this page still looks unreliable after any retry, for human review.
    needs_review: bool = False

    # Rendered page image in object storage (set when the page was OCR'd).
    image_uri: Optional[str] = None

    notes: list[str] = Field(default_factory=list)


class NormalizedDocs(ArtifactModel):
    """Clean text + page map + file-type guess + quality score, for one file.

    Produced by the Normalizer; consumed by Annexurization (and indirectly
    everything downstream, which reads text rather than pixels).
    """

    artifact_type = "NormalizedDocs"
    schema_version = "1"

    source_file_id: str
    original_filename: str
    detected_file_type: FileType
    detected_mime_type: Optional[str] = None

    # Concatenation of every page's text (page-break separated). Offsets in each
    # PageText index into this string, so any span traces to its source page.
    #
    # SCALE: the bulk text does NOT live in the Postgres artifact — it's stored as
    # a GCS blob (`text_blob_uri`) and `full_text` / `PageText.text` are left empty
    # in the persisted row. Call ``textio.hydrate(doc, storage)`` to refill them
    # from the blob (slicing by the char offsets). Keeps the DB row small while a
    # 10K-page document's text scales in cheap object storage. Old artifacts that
    # have inline text and no `text_blob_uri` still work (hydrate is a no-op).
    full_text: str = ""
    text_blob_uri: Optional[str] = None

    pages: list[PageText]

    # PDF bookmarks / table-of-contents, resolved to global page numbers. Empty
    # for non-PDF files or PDFs without an outline. Feeds Annexurization Signal A.
    outline: list[OutlineEntry] = Field(default_factory=list)

    # Aggregate language mix across the document.
    languages: list[LanguageShare] = Field(default_factory=list)

    # ── Text-reliability signals (use all three; no single number = "trust") ──
    # Average per-page confidence, weighted by text length — overall cleanliness
    # of the bulk text. (Renamed from `quality_score`; old artifacts still load.)
    mean_text_confidence: float = Field(
        default=1.0,
        ge=0.0,
        le=1.0,
        validation_alias=AliasChoices("mean_text_confidence", "quality_score"),
    )
    # The WORST page's confidence — the weakest link. Catches a few bad (often
    # short) pages that the length-weighted mean would otherwise hide.
    weakest_page_confidence: float = Field(default=1.0, ge=0.0, le=1.0)
    # Fraction of pages below the confidence threshold — how widespread the
    # problem is. Pair with `low_confidence_pages` for the exact page numbers.
    low_confidence_page_ratio: float = Field(default=0.0, ge=0.0, le=1.0)

    # Pages still below the confidence threshold after retry (the page numbers).
    low_confidence_pages: list[int] = Field(default_factory=list)

    # Document-level review flag: true if ANY page is below the confidence
    # threshold. NON-BLOCKING — the file still flows downstream; this is a signal
    # for confidence propagation + the human-review loop (Gap & Confidence rolls it
    # into the GapReport; the lawyer verifies the flagged pages at Counsel Gate 1).
    needs_review: bool = False

    page_count: int = 0
    char_count: int = 0
    word_count: int = 0

    # File-level notes/warnings (e.g. "password-protected", "0 pages extracted").
    warnings: list[str] = Field(default_factory=list)
