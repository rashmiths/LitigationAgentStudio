"""Extractor contract and the intermediate page representation."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional, Protocol

from ..schemas import ExtractionMethod, FileType


@dataclass
class RawPage:
    """One page before cleaning/assembly.

    Exactly one of two shapes:
      * text already available → set ``text`` + ``method`` (native_text/parsed);
      * page needs OCR → set ``needs_ocr=True`` and ``image_png`` (a rendered
        PNG of the page) which the Normalizer will OCR (and retry if shaky).
    """

    origin: str = "primary"
    source_page_in_origin: Optional[int] = None

    text: Optional[str] = None
    method: ExtractionMethod = ExtractionMethod.EMPTY
    confidence: float = 1.0

    needs_ocr: bool = False
    image_png: Optional[bytes] = None

    # For the low-confidence retry: re-render this same PDF page at a higher DPI.
    # Holds (original_pdf_bytes, zero-based page index). None for non-PDF pages,
    # where retry simply re-OCRs the same image at higher effort.
    rerender_pdf: Optional[tuple[bytes, int]] = None

    notes: list[str] = field(default_factory=list)


@dataclass
class Attachment:
    """A nested file (e.g. an email attachment) to normalize recursively."""

    filename: str
    data: bytes


@dataclass
class RawOutline:
    """A bookmark/TOC entry before its page is mapped to a global page number."""

    title: str
    level: int  # 0 = top-level
    source_page_in_origin: int  # 1-based page within this origin/file
    origin: str = "primary"


@dataclass
class ExtractionOutput:
    file_type: FileType
    pages: list[RawPage] = field(default_factory=list)
    attachments: list[Attachment] = field(default_factory=list)
    outline: list[RawOutline] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


class Extractor(Protocol):
    """Turns raw bytes into an ExtractionOutput."""

    def extract(self, data: bytes, filename: str) -> ExtractionOutput:
        ...
