"""Canonical object-storage key layout, shared by every agent.

PERMANENT (kept):
    <prefix>/<case_id>/raw/<source_file_id>/<filename>            raw upload
    <prefix>/<case_id>/derived/<source_file_id>/normalized_text.txt   canonical text

RECLAIMABLE (under <prefix>/cache/ — GCS lifecycle auto-deletes; see DEPLOY.md):
    <prefix>/cache/pages/<case_id>/<source_file_id>/p<NNNN>.png  rendered page image (30d)
    <prefix>/cache/ocr/<case_id>/<source_file_id>/p<NNNN>.json   per-page OCR sidecar (7d)

The reclaimable artifacts are *derived* (re-creatable from the raw file) — the
``cache/`` prefix is a stable top-level path so a single lifecycle rule can target
them (a rule can't match the case-id buried mid-path). Centralising keys keeps the
bucket browsable and prevents key drift between agents.
"""

from __future__ import annotations

import uuid

from ..config import get_settings


def _prefix() -> str:
    return get_settings().gcs_prefix.strip("/")


def _cache_prefix() -> str:
    return f"{_prefix()}/cache"


# ── permanent ────────────────────────────────────────────────────────────────
def raw_key(case_id: uuid.UUID, source_file_id: uuid.UUID, filename: str) -> str:
    return f"{_prefix()}/{case_id}/raw/{source_file_id}/{filename}"


def derived_key(case_id: uuid.UUID, source_file_id: uuid.UUID, name: str) -> str:
    return f"{_prefix()}/{case_id}/derived/{source_file_id}/{name}"


def normalized_text_key(case_id: uuid.UUID, source_file_id: uuid.UUID) -> str:
    """Canonical assembled clean text for a file (the NormalizedDocs `full_text`).
    Persistent — keeps bulk text out of the Postgres artifact row and out of the
    lifecycle-managed ``cache/`` prefix."""
    return f"{_prefix()}/{case_id}/derived/{source_file_id}/normalized_text.txt"


# ── reclaimable (lifecycle-managed under cache/) ──────────────────────────────
def page_image_key(case_id: uuid.UUID, source_file_id: uuid.UUID, page_number: int) -> str:
    """Rendered page image. Derived from the raw file; reused by Annexurization's
    weak-page escalation + the UI, then reclaimed by lifecycle."""
    return f"{_cache_prefix()}/pages/{case_id}/{source_file_id}/p{page_number:04d}.png"


def page_ocr_prefix(case_id: uuid.UUID, source_file_id: uuid.UUID) -> str:
    """Prefix under which per-page OCR result sidecars live (for resume scans)."""
    return f"{_cache_prefix()}/ocr/{case_id}/{source_file_id}/"


def page_ocr_key(case_id: uuid.UUID, source_file_id: uuid.UUID, page_number: int) -> str:
    """Sidecar holding one page's resolved OCR result. Its existence means that
    page is done — a re-run loads it instead of re-OCRing (resumability)."""
    return f"{page_ocr_prefix(case_id, source_file_id)}p{page_number:04d}.json"
