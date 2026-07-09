"""Per-format extractors that turn raw bytes into per-page units.

An extractor only *extracts*: it returns already-available text for digital
pages, or a rendered page image for pages that need OCR, plus any attachments to
process recursively. OCR, cleaning, language detection, retry and assembly all
live in the Normalizer agent — extractors never call tools or spawn work.
"""

from .base import Attachment, ExtractionOutput, Extractor, RawOutline, RawPage
from .dispatch import extract

__all__ = [
    "Attachment",
    "ExtractionOutput",
    "Extractor",
    "RawOutline",
    "RawPage",
    "extract",
]
