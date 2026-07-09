"""Image extractor: normalize to PNG page(s) for OCR (handles multi-page TIFF)."""

from __future__ import annotations

from io import BytesIO

from ..schemas import FileType
from .base import ExtractionOutput, RawPage


def _to_png(pil_image) -> bytes:  # type: ignore[no-untyped-def]
    from PIL import ImageOps

    # Honor EXIF orientation so a sideways phone scan is uprighted before OCR.
    try:
        pil_image = ImageOps.exif_transpose(pil_image)
    except Exception:  # noqa: BLE001 - no / bad EXIF → leave as-is
        pass
    if pil_image.mode not in ("RGB", "L"):
        pil_image = pil_image.convert("RGB")
    buffer = BytesIO()
    pil_image.save(buffer, format="PNG")
    return buffer.getvalue()


class ImageExtractor:
    """Turns a standalone image into one OCR page per frame."""

    def extract(self, data: bytes, filename: str) -> ExtractionOutput:
        from PIL import Image, ImageSequence

        warnings: list[str] = []
        try:
            img = Image.open(BytesIO(data))
        except Exception as exc:  # noqa: BLE001
            return ExtractionOutput(
                file_type=FileType.IMAGE,
                pages=[],
                warnings=[f"could not open image ({exc})"],
            )

        pages: list[RawPage] = []
        for idx, frame in enumerate(ImageSequence.Iterator(img)):
            try:
                png = _to_png(frame.copy())
            except Exception as exc:  # noqa: BLE001
                warnings.append(f"frame {idx + 1}: convert failed ({exc})")
                continue
            pages.append(
                RawPage(
                    source_page_in_origin=idx + 1,
                    needs_ocr=True,
                    image_png=png,
                )
            )

        return ExtractionOutput(file_type=FileType.IMAGE, pages=pages, warnings=warnings)
