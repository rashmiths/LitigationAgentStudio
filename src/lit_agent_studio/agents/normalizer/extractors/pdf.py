"""PDF extractor: native text where present, rendered page images where scanned."""

from __future__ import annotations

from io import BytesIO

from ..schemas import ExtractionMethod, FileType
from .base import ExtractionOutput, RawOutline, RawPage

# A page with at least this many "meaningful" characters is treated as digital;
# below it we assume the page is scanned and route it to OCR.
_MIN_NATIVE_CHARS = 15


def extract_pdf_outline(pdf_bytes: bytes) -> list[RawOutline]:
    """Read the PDF bookmarks/table-of-contents (best effort).

    Captured at normalize time so Annexurization's strongest boundary signal is
    available without re-opening the PDF. Page numbers are 1-based within the
    file. Entries whose destination has no resolvable page are skipped.
    """
    import pypdfium2 as pdfium

    entries: list[RawOutline] = []
    try:
        pdf = pdfium.PdfDocument(pdf_bytes)
    except Exception:
        return entries
    try:
        for bookmark in pdf.get_toc():
            try:
                dest = bookmark.get_dest()
                if dest is None:
                    continue
                page_index = dest.get_index()
                if page_index is None:
                    continue
                title = (bookmark.get_title() or "").strip()
                if not title:
                    continue
                entries.append(
                    RawOutline(
                        title=title,
                        level=int(getattr(bookmark, "level", 0) or 0),
                        source_page_in_origin=page_index + 1,
                    )
                )
            except Exception:
                continue  # one bad bookmark must not lose the rest
    except Exception:
        return entries
    finally:
        pdf.close()
    return entries


def render_pdf_page(pdf_bytes: bytes, page_index: int, dpi: int) -> bytes:
    """Render a single PDF page to PNG bytes at the given DPI."""
    import pypdfium2 as pdfium

    pdf = pdfium.PdfDocument(pdf_bytes)
    try:
        page = pdf[page_index]
        bitmap = page.render(scale=dpi / 72.0)
        pil_image = bitmap.to_pil()
        buffer = BytesIO()
        pil_image.save(buffer, format="PNG")
        return buffer.getvalue()
    finally:
        pdf.close()


def _meaningful_len(text: str) -> int:
    return len("".join(ch for ch in text if not ch.isspace()))


def _image_coverage(page) -> float:  # type: ignore[no-untyped-def]
    """Fraction of the page area covered by raster images (capped at 1.0).

    Used to tell a decorative logo (small) from a pasted scan/figure (large), so
    a typed page that also holds an image gets routed to OCR rather than read
    text-only. Vector graphics aren't counted (only raster XObjects)."""
    try:
        page_area = float(page.width) * float(page.height)
        if page_area <= 0:
            return 0.0
        img_area = 0.0
        for im in page.images:
            w = abs(float(im.get("x1", 0)) - float(im.get("x0", 0)))
            h = abs(float(im.get("bottom", 0)) - float(im.get("top", 0)))
            img_area += w * h
        return min(1.0, img_area / page_area)
    except Exception:  # noqa: BLE001 - coverage is best-effort
        return 0.0


class PdfExtractor:
    """Extracts a PDF page by page, classifying each as digital or scanned."""

    def __init__(self, render_dpi: int, image_coverage_threshold: float = 0.15) -> None:
        self._dpi = render_dpi
        self._img_threshold = image_coverage_threshold

    def extract(self, data: bytes, filename: str) -> ExtractionOutput:
        warnings: list[str] = []

        signals = self._page_signals(data, warnings)
        if signals is None:
            # Could not parse the text layer at all; OCR everything.
            return self._all_ocr(data, warnings)

        pages: list[RawPage] = []
        native_count = 0
        ocr_count = 0
        for idx, (text, image_coverage) in enumerate(signals):
            # DIRECT only if there's a real text layer AND no substantial raster
            # image on the page. A typed page with a pasted scan/figure (high
            # coverage) goes to OCR so its image content isn't lost.
            has_text = _meaningful_len(text) >= _MIN_NATIVE_CHARS
            if has_text and image_coverage < self._img_threshold:
                native_count += 1
                pages.append(
                    RawPage(
                        source_page_in_origin=idx + 1,
                        text=text,
                        method=ExtractionMethod.NATIVE_TEXT,
                        confidence=1.0,
                    )
                )
            else:
                ocr_count += 1
                page = self._ocr_page(data, idx)
                if has_text:
                    page.notes.append(
                        f"mixed page: text + image (coverage {image_coverage:.0%}) → OCR"
                    )
                pages.append(page)

        if native_count and ocr_count:
            file_type = FileType.PDF_MIXED
        elif ocr_count and not native_count:
            file_type = FileType.PDF_SCANNED
        else:
            file_type = FileType.PDF_DIGITAL

        return ExtractionOutput(
            file_type=file_type,
            pages=pages,
            outline=extract_pdf_outline(data),
            warnings=warnings,
        )

    # ── internals ────────────────────────────────────────────────────────────
    def _page_signals(
        self, data: bytes, warnings: list[str]
    ) -> list[tuple[str, float]] | None:
        """Per page: (native text, raster-image coverage fraction). One pdfplumber
        pass. `layout=True` preserves spatial layout (helps tables/columns)."""
        try:
            import pdfplumber

            out: list[tuple[str, float]] = []
            with pdfplumber.open(BytesIO(data)) as pdf:
                for page in pdf.pages:
                    try:
                        text = page.extract_text(layout=True) or ""
                    except Exception:  # noqa: BLE001 - layout mode can choke; fall back
                        text = page.extract_text() or ""
                    out.append((text, _image_coverage(page)))
            return out
        except Exception as exc:  # noqa: BLE001
            warnings.append(f"text-layer extraction failed ({exc}); using OCR")
            return None

    def _page_count(self, data: bytes) -> int:
        import pypdfium2 as pdfium

        pdf = pdfium.PdfDocument(data)
        try:
            return len(pdf)
        finally:
            pdf.close()

    def _ocr_page(self, data: bytes, idx: int) -> RawPage:
        # Lazy render: defer rendering to OCR time (in the agent's thread pool),
        # so rendering is parallelized and a resumed run skips done pages without
        # re-rendering. `rerender_pdf` carries the source for on-demand render.
        return RawPage(
            source_page_in_origin=idx + 1,
            needs_ocr=True,
            image_png=None,
            rerender_pdf=(data, idx),
        )

    def _all_ocr(self, data: bytes, warnings: list[str]) -> ExtractionOutput:
        try:
            count = self._page_count(data)
        except Exception as exc:  # noqa: BLE001
            warnings.append(f"could not open PDF ({exc})")
            return ExtractionOutput(file_type=FileType.UNKNOWN, pages=[], warnings=warnings)

        pages = [self._ocr_page(data, idx) for idx in range(count)]
        return ExtractionOutput(
            file_type=FileType.PDF_SCANNED,
            pages=pages,
            outline=extract_pdf_outline(data),
            warnings=warnings,
        )
