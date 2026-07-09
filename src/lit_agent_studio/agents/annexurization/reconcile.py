"""Reconcile boundary candidates from all signals into a lossless partition.

The output always covers ``[1, page_count]`` with no gaps and no overlaps: every
page belongs to exactly one segment. Under-segmentation (merging two real
documents) is the worse failure for legal bundles, so the cluster tolerance
defaults to 0 (exact-page dedup) — never chain adjacent single-page exhibits.
"""

from __future__ import annotations

from dataclasses import dataclass

from .schemas import Boundary, BoundaryCandidate

# Per-signal weights used in the reconciled cluster score.
DEFAULT_WEIGHTS: dict[str, float] = {
    "bookmark": 1.0,
    "llm": 1.0,
    "cover": 0.5,
}

DEFAULT_CONFIDENCE_FLOOR = 0.6
DEFAULT_CLUSTER_TOLERANCE = 0  # exact-page dedup; do NOT raise (see module docstring)


@dataclass
class _Cluster:
    pages: list[int]
    candidates: list[BoundaryCandidate]


def reconcile(
    candidates: list[BoundaryCandidate],
    page_count: int,
    *,
    weights: dict[str, float] | None = None,
    confidence_floor: float = DEFAULT_CONFIDENCE_FLOOR,
    cluster_tolerance: int = DEFAULT_CLUSTER_TOLERANCE,
) -> list[Boundary]:
    """Combine candidate start-pages into accepted, chained boundaries."""
    if page_count <= 0:
        return []
    weights = weights or DEFAULT_WEIGHTS

    clusters = _cluster(candidates, cluster_tolerance)

    accepted: dict[int, tuple[float, str | None]] = {}  # page -> (score, title)
    for cluster in clusters:
        score = _cluster_score(cluster, weights)
        page = _cluster_page(cluster, weights)
        title = _cluster_title(cluster)
        if score >= confidence_floor:
            prev = accepted.get(page)
            if prev is None or score > prev[0]:
                accepted[page] = (score, title)

    # Force page 1 to be a start (lossless partition must begin at 1).
    phantom_pages: set[int] = set()
    if 1 not in accepted:
        accepted[1] = (0.0, None)
        phantom_pages.add(1)

    # Clamp + sort start pages.
    starts = sorted(p for p in accepted if 1 <= p <= page_count)

    boundaries: list[Boundary] = []
    for seq, start in enumerate(starts):
        end = (starts[seq + 1] - 1) if seq + 1 < len(starts) else page_count
        score, title = accepted[start]
        boundaries.append(
            Boundary(
                seq=seq,
                start_page=start,
                end_page=end,
                confidence=round(score, 4),
                title=title,
                is_phantom=start in phantom_pages,
            )
        )

    _assert_partition(boundaries, page_count)
    return boundaries


def _cluster(candidates: list[BoundaryCandidate], tolerance: int) -> list[_Cluster]:
    """Group candidates whose pages fall within `tolerance` of each other."""
    if not candidates:
        return []
    ordered = sorted(candidates, key=lambda c: c.page)
    clusters: list[_Cluster] = []
    current = _Cluster(pages=[ordered[0].page], candidates=[ordered[0]])
    for cand in ordered[1:]:
        if cand.page - current.pages[-1] <= tolerance:
            current.pages.append(cand.page)
            current.candidates.append(cand)
        else:
            clusters.append(current)
            current = _Cluster(pages=[cand.page], candidates=[cand])
    clusters.append(current)
    return clusters


def _cluster_score(cluster: _Cluster, weights: dict[str, float]) -> float:
    """Weighted mean of the max confidence per signal kind, capped at 1.0."""
    max_per_kind: dict[str, float] = {}
    for cand in cluster.candidates:
        prev = max_per_kind.get(cand.signal_kind, 0.0)
        max_per_kind[cand.signal_kind] = max(prev, cand.confidence)
    num = sum(conf * weights.get(kind, 0.0) for kind, conf in max_per_kind.items())
    den = sum(weights.get(kind, 0.0) for kind in max_per_kind)
    if den == 0:
        return 0.0
    return min(num / den, 1.0)


def _cluster_page(cluster: _Cluster, weights: dict[str, float]) -> int:
    """The page of the single highest-weighted vote in the cluster."""
    best = max(
        cluster.candidates,
        key=lambda c: (weights.get(c.signal_kind, 0.0), c.confidence),
    )
    return best.page


def _cluster_title(cluster: _Cluster) -> str | None:
    for cand in cluster.candidates:
        if cand.title:
            return cand.title
    return None


def _assert_partition(boundaries: list[Boundary], page_count: int) -> None:
    if not boundaries:
        return
    assert boundaries[0].start_page == 1, "partition must start at page 1"
    assert boundaries[-1].end_page == page_count, "partition must end at page_count"
    for i in range(len(boundaries) - 1):
        assert boundaries[i].end_page + 1 == boundaries[i + 1].start_page, (
            "partition has a gap or overlap between segments"
        )
