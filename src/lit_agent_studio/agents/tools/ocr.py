"""OCR tool — Google Document AI (Document OCR processor).

Operates on a *single page image* at a time. The Normalizer renders each PDF
page (or uses a standalone image) and calls this tool per page, which keeps the
page map exact, sidesteps online page limits, and makes the low-confidence retry
a simple "re-render this one page bigger and call again".
"""

from __future__ import annotations

import random
import time
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Optional

from google.api_core.client_options import ClientOptions
from google.cloud import documentai

from ...config import Settings, get_settings
from .base import Tool, ToolError

# Transient Document AI errors worth retrying (rate limits / availability).
_RETRYABLE_HINTS = (
    "429", "500", "502", "503", "504", "quota", "resource exhausted",
    "resource_exhausted", "deadline", "unavailable", "timeout", "internal error",
)
_MAX_TRIES = 6
_BASE_DELAY = 2.0
_MAX_DELAY = 60.0


def _is_retryable(exc: Exception) -> bool:
    msg = str(exc).lower()
    return any(hint in msg for hint in _RETRYABLE_HINTS)


@dataclass
class OcrRequest:
    image_bytes: bytes
    mime_type: str = "image/png"
    language_hints: Optional[list[str]] = None
    # Retry pass asks for premium features (better on hard scans).
    high_effort: bool = False


@dataclass
class OcrResult:
    text: str
    confidence: float  # 0..1 mean token confidence
    detected_languages: list[str] = field(default_factory=list)
    image_quality_score: Optional[float] = None  # 0..1 if the processor returns it


@lru_cache(maxsize=1)
def _client(endpoint: str) -> documentai.DocumentProcessorServiceClient:
    return documentai.DocumentProcessorServiceClient(
        client_options=ClientOptions(api_endpoint=endpoint)
    )


class OcrTool(Tool[OcrRequest, OcrResult]):
    """Run Document AI OCR on one page image."""

    name = "ocr"

    def __init__(self, settings: Optional[Settings] = None) -> None:
        self._settings = settings or get_settings()
        if not self._settings.docai_ocr_processor_id:
            raise ToolError("DOCAI_OCR_PROCESSOR_ID is not configured")
        self._endpoint = f"{self._settings.docai_location}-documentai.googleapis.com"

    def _processor_name(self) -> str:
        s = self._settings
        if s.docai_ocr_processor_version:
            return (
                f"projects/{s.gcp_project_id}/locations/{s.docai_location}"
                f"/processors/{s.docai_ocr_processor_id}"
                f"/processorVersions/{s.docai_ocr_processor_version}"
            )
        return s.docai_processor_path

    def run(self, request: OcrRequest) -> OcrResult:
        client = _client(self._endpoint)
        hints = request.language_hints or self._settings.language_hints

        ocr_config = documentai.OcrConfig(
            hints=documentai.OcrConfig.Hints(language_hints=hints),
            enable_image_quality_scores=True,
        )
        if request.high_effort:
            # Premium features improve hard scans; harmless if unsupported.
            ocr_config.premium_features = documentai.OcrConfig.PremiumFeatures(
                compute_style_info=False,
                enable_selection_mark_detection=True,
                enable_math_ocr=False,
            )

        process_request = documentai.ProcessRequest(
            name=self._processor_name(),
            raw_document=documentai.RawDocument(
                content=request.image_bytes, mime_type=request.mime_type
            ),
            process_options=documentai.ProcessOptions(ocr_config=ocr_config),
        )

        last_exc: Optional[Exception] = None
        for attempt in range(_MAX_TRIES):
            try:
                result = client.process_document(request=process_request)
                return self._parse(result.document)
            except Exception as exc:  # noqa: BLE001
                last_exc = exc
                if not _is_retryable(exc) or attempt == _MAX_TRIES - 1:
                    break
                delay = min(_BASE_DELAY * (2**attempt), _MAX_DELAY) + random.uniform(0, 1.5)
                time.sleep(delay)

        raise ToolError(f"Document AI OCR failed: {last_exc}") from last_exc

    @staticmethod
    def _parse(document: documentai.Document) -> OcrResult:
        text = document.text or ""

        confidences: list[float] = []
        detected: list[str] = []
        image_quality: Optional[float] = None

        for page in document.pages:
            for token in page.tokens:
                conf = token.layout.confidence
                if conf:
                    confidences.append(conf)
            for lang in page.detected_languages:
                if lang.language_code:
                    detected.append(lang.language_code)
            scores = getattr(page, "image_quality_scores", None)
            if scores is not None and getattr(scores, "quality_score", 0):
                image_quality = scores.quality_score

        mean_conf = sum(confidences) / len(confidences) if confidences else 0.0
        # De-duplicate detected languages preserving order.
        seen: set[str] = set()
        langs = [x for x in detected if not (x in seen or seen.add(x))]

        return OcrResult(
            text=text,
            confidence=round(mean_conf, 4),
            detected_languages=langs,
            image_quality_score=image_quality,
        )
