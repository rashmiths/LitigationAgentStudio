"""Normalizer — precursor agent #1.

Turns every uploaded file into clean, machine-readable text with a page map that
traces any span back to its source page, plus a file-type guess and a quality
score. Produces one ``NormalizedDocs`` artifact per source file.
"""

from .agent import NormalizerAgent, build_normalizer
from .schemas import (
    ExtractionMethod,
    FileType,
    NormalizedDocs,
    OutlineEntry,
    PageText,
)

__all__ = [
    "ExtractionMethod",
    "FileType",
    "NormalizedDocs",
    "NormalizerAgent",
    "OutlineEntry",
    "PageText",
    "build_normalizer",
]
