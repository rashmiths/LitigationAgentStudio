"""Gemini tool on Vertex AI — structured-JSON generation with image escalation.

Used by Annexurization for boundary detection (gemini-2.5-pro) and per-segment
enrichment (gemini-2.5-flash). Single capability: send a system + user message
(optionally with page images for weak-OCR pages) and get back validated JSON.
Wrapped in exponential-backoff retry on transient Vertex errors.
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Any, Optional

from ...config import Settings, get_settings
from .base import Tool, ToolError

# Substrings that mark a transient, retryable Vertex error.
_RETRYABLE_HINTS = (
    "429",
    "500",
    "502",
    "503",
    "504",
    "quota",
    "resource exhausted",
    "resource_exhausted",
    "deadline",
    "unavailable",
    "timeout",
    "connection reset",
    "internal error",
)

_MAX_TRIES = 6
_BASE_DELAY = 2.0
_MAX_DELAY = 60.0


@dataclass
class GeminiImage:
    data: bytes
    mime_type: str = "image/png"


@dataclass
class GeminiRequest:
    system: str
    user: str
    model: str
    images: list[GeminiImage] = field(default_factory=list)
    temperature: float = 0.0
    max_output_tokens: int = 8192
    # A Pydantic model class used as the response schema (best adherence).
    response_schema: Optional[type] = None


@dataclass
class GeminiResult:
    text: str
    data: dict[str, Any]  # parsed JSON object (best effort)


@lru_cache(maxsize=1)
def _client(project: str, location: str):  # type: ignore[no-untyped-def]
    from google import genai

    return genai.Client(vertexai=True, project=project, location=location)


def _is_retryable(exc: Exception) -> bool:
    msg = str(exc).lower()
    return any(hint in msg for hint in _RETRYABLE_HINTS)


class GeminiTool(Tool[GeminiRequest, GeminiResult]):
    """Generate structured JSON from Gemini on Vertex AI."""

    name = "gemini"

    def __init__(self, settings: Optional[Settings] = None) -> None:
        self._settings = settings or get_settings()
        if not self._settings.gcp_project_id:
            raise ToolError("GCP_PROJECT_ID is not configured")

    def run(self, request: GeminiRequest) -> GeminiResult:
        from google.genai import types

        client = _client(self._settings.gcp_project_id, self._settings.vertex_location)

        parts: list[Any] = [types.Part(text=request.user)]
        for img in request.images:
            parts.append(types.Part.from_bytes(data=img.data, mime_type=img.mime_type))

        config = types.GenerateContentConfig(
            system_instruction=request.system,
            temperature=request.temperature,
            max_output_tokens=request.max_output_tokens,
            response_mime_type="application/json",
            response_schema=request.response_schema,
        )

        last_exc: Optional[Exception] = None
        for attempt in range(_MAX_TRIES):
            try:
                response = client.models.generate_content(
                    model=request.model,
                    contents=[types.Content(role="user", parts=parts)],
                    config=config,
                )
                return self._parse(response)
            except Exception as exc:  # noqa: BLE001
                last_exc = exc
                if not _is_retryable(exc) or attempt == _MAX_TRIES - 1:
                    break
                delay = min(_BASE_DELAY * (2**attempt), _MAX_DELAY)
                time.sleep(delay)

        raise ToolError(f"Gemini call failed: {last_exc}") from last_exc

    @staticmethod
    def _parse(response: Any) -> GeminiResult:
        text = getattr(response, "text", None) or ""
        # google-genai populates `.parsed` when a response_schema is given.
        parsed = getattr(response, "parsed", None)
        if parsed is not None and hasattr(parsed, "model_dump"):
            return GeminiResult(text=text, data=parsed.model_dump())
        try:
            data = json.loads(text) if text else {}
            if not isinstance(data, dict):
                data = {"value": data}
        except json.JSONDecodeError:
            data = {}
        return GeminiResult(text=text, data=data)
