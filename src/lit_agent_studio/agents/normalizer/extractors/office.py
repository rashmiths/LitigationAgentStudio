"""Office + plain-text extractors. These yield directly-read text (no OCR).

Office files can also embed *images* (a pasted scan/figure); those are returned
as attachments so the Normalizer's recursion OCRs them — text-only parsing would
miss their content.
"""

from __future__ import annotations

import zipfile
from io import BytesIO

from ..schemas import ExtractionMethod, FileType
from .base import Attachment, ExtractionOutput, RawPage

_IMAGE_EXTS = ("png", "jpg", "jpeg", "tif", "tiff", "bmp", "gif", "webp")
_MIN_EMBEDDED_PX = 200  # skip decorative icons/bullets/logos below this on a side


def _parsed_page(text: str, page_no: int, note: str | None = None) -> RawPage:
    return RawPage(
        source_page_in_origin=page_no,
        text=text,
        method=ExtractionMethod.PARSED,
        confidence=1.0,
        notes=[note] if note else [],
    )


def _embedded_images(data: bytes, media_prefix: str, warnings: list[str]) -> list[Attachment]:
    """Pull substantial raster images out of an OOXML file's media folder so they
    can be OCR'd. Skips tiny decorative images and vector (emf/wmf)."""
    from PIL import Image

    out: list[Attachment] = []
    try:
        with zipfile.ZipFile(BytesIO(data)) as zf:
            for name in zf.namelist():
                if not name.startswith(media_prefix):
                    continue
                if name.rsplit(".", 1)[-1].lower() not in _IMAGE_EXTS:
                    continue
                raw = zf.read(name)
                try:
                    with Image.open(BytesIO(raw)) as im:
                        w, h = im.size
                except Exception:  # noqa: BLE001 - unreadable/vector → skip
                    continue
                if w < _MIN_EMBEDDED_PX or h < _MIN_EMBEDDED_PX:
                    continue  # decorative
                out.append(Attachment(filename=name.rsplit("/", 1)[-1], data=raw))
    except Exception as exc:  # noqa: BLE001 - best-effort
        warnings.append(f"embedded-image scan failed ({exc})")
    return out


class DocxExtractor:
    """DOCX → one logical page (DOCX has no reliable intrinsic pagination)."""

    def extract(self, data: bytes, filename: str) -> ExtractionOutput:
        from docx import Document

        try:
            document = Document(BytesIO(data))
        except Exception as exc:  # noqa: BLE001
            return ExtractionOutput(
                file_type=FileType.DOCX, warnings=[f"could not open docx ({exc})"]
            )

        parts: list[str] = [p.text for p in document.paragraphs if p.text.strip()]
        for table in document.tables:
            for row in table.rows:
                cells = [c.text.strip() for c in row.cells]
                if any(cells):
                    parts.append("\t".join(cells))

        text = "\n".join(parts)
        page = _parsed_page(text, 1, note="docx: no intrinsic pagination")
        warnings: list[str] = []
        images = _embedded_images(data, "word/media/", warnings)
        return ExtractionOutput(
            file_type=FileType.DOCX, pages=[page], attachments=images, warnings=warnings
        )


class XlsxExtractor:
    """XLSX → one page per worksheet."""

    def extract(self, data: bytes, filename: str) -> ExtractionOutput:
        from openpyxl import load_workbook

        try:
            wb = load_workbook(BytesIO(data), read_only=True, data_only=True)
        except Exception as exc:  # noqa: BLE001
            return ExtractionOutput(
                file_type=FileType.XLSX, warnings=[f"could not open xlsx ({exc})"]
            )

        pages: list[RawPage] = []
        for i, ws in enumerate(wb.worksheets):
            rows: list[str] = []
            for row in ws.iter_rows(values_only=True):
                cells = ["" if v is None else str(v) for v in row]
                if any(c.strip() for c in cells):
                    rows.append("\t".join(cells))
            text = f"# Sheet: {ws.title}\n" + "\n".join(rows)
            pages.append(_parsed_page(text, i + 1, note=f"sheet: {ws.title}"))
        wb.close()
        return ExtractionOutput(file_type=FileType.XLSX, pages=pages)


class PptxExtractor:
    """PPTX → one page per slide."""

    def extract(self, data: bytes, filename: str) -> ExtractionOutput:
        from pptx import Presentation

        try:
            prs = Presentation(BytesIO(data))
        except Exception as exc:  # noqa: BLE001
            return ExtractionOutput(
                file_type=FileType.PPTX, warnings=[f"could not open pptx ({exc})"]
            )

        pages: list[RawPage] = []
        for i, slide in enumerate(prs.slides):
            parts: list[str] = []
            for shape in slide.shapes:
                if shape.has_text_frame:
                    for para in shape.text_frame.paragraphs:
                        line = "".join(run.text for run in para.runs)
                        if line.strip():
                            parts.append(line)
            pages.append(_parsed_page("\n".join(parts), i + 1, note=f"slide {i + 1}"))
        warnings: list[str] = []
        images = _embedded_images(data, "ppt/media/", warnings)
        return ExtractionOutput(
            file_type=FileType.PPTX, pages=pages, attachments=images, warnings=warnings
        )


class TextExtractor:
    """Plain text / markdown → one page."""

    def extract(self, data: bytes, filename: str) -> ExtractionOutput:
        for encoding in ("utf-8", "utf-16", "latin-1"):
            try:
                text = data.decode(encoding)
                break
            except UnicodeDecodeError:
                continue
        else:
            text = data.decode("utf-8", errors="replace")
        return ExtractionOutput(file_type=FileType.TEXT, pages=[_parsed_page(text, 1)])
