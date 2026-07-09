"""Pick the right extractor for a file and run it."""

from __future__ import annotations

from ..schemas import FileType
from ..sniff import detect_file_type
from .archive import ZipExtractor
from .base import ExtractionOutput
from .email_extract import EmailExtractor
from .image import ImageExtractor
from .office import DocxExtractor, PptxExtractor, TextExtractor, XlsxExtractor
from .pdf import PdfExtractor


def extract(
    data: bytes,
    filename: str,
    *,
    render_dpi: int,
    image_coverage_threshold: float = 0.15,
) -> ExtractionOutput:
    """Detect the file type and dispatch to the matching extractor."""
    file_type = detect_file_type(filename, data)

    if file_type in (FileType.PDF_DIGITAL, FileType.PDF_SCANNED, FileType.PDF_MIXED):
        return PdfExtractor(
            render_dpi=render_dpi, image_coverage_threshold=image_coverage_threshold
        ).extract(data, filename)
    if file_type is FileType.IMAGE:
        return ImageExtractor().extract(data, filename)
    if file_type is FileType.EMAIL:
        return EmailExtractor().extract(data, filename)
    if file_type is FileType.DOCX:
        return DocxExtractor().extract(data, filename)
    if file_type is FileType.XLSX:
        return XlsxExtractor().extract(data, filename)
    if file_type is FileType.PPTX:
        return PptxExtractor().extract(data, filename)
    if file_type is FileType.TEXT:
        return TextExtractor().extract(data, filename)
    if file_type is FileType.ZIP:
        return ZipExtractor().extract(data, filename)

    return ExtractionOutput(
        file_type=FileType.UNKNOWN,
        warnings=[f"unsupported file type for {filename!r} — please upload it as a PDF"],
    )
