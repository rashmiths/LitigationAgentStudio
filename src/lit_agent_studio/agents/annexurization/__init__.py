"""Annexurization — precursor agent #3.

Splits each file's NormalizedDocs into labelled, classified document units
(``AnnexureSet``), reusing the OCR/text/page-images the Normalizer already
produced. Boundary detection combines three signals (PDF outline, cover-page
heuristics, a windowed LLM vote) reconciled into a lossless page partition;
enrichment labels each segment and flags stand-alone legal items.

Runs per file, with a resumable checkpoint so 10K-page bundles retry from where
they failed.
"""

from .agent import AnnexurizationAgent, build_annexurizer
from .schemas import AnnexureSet, Boundary, BoundaryCandidate, Segment
from .taxonomy import get_taxonomy

__all__ = [
    "AnnexureSet",
    "AnnexurizationAgent",
    "Boundary",
    "BoundaryCandidate",
    "Segment",
    "build_annexurizer",
    "get_taxonomy",
]
