"""Phase 2 coreference — PARTY merge (candidates → LLM confirm → apply).

The extractor makes one party node per mention per document, so the same
real-world party appears many times under slightly different names. This module
groups those mentions:

* `cluster_parties` — the LLM confirm step: given a block of party nodes (referenced
  by short local index, never UUID), return groups it is confident are the SAME
  party. Non-fatal on failure (returns empty).
* `resolve_merges` — PURE: turn the LLM's index-based clusters into concrete,
  validated merge ops (drops low-confidence / malformed / overlapping clusters).
* `apply_merges` — DB: point each loser's `merged_into_id` at the canonical (kept,
  never deleted → reversible) and record a `coreference` edge with reason+confidence.
* `block_parties` — cheap fuzzy pre-chunking so a huge party set still fits the
  LLM batch; the common case (few parties) is a single block.

Precision over recall throughout: a node not confidently grouped stays standalone.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Optional

from ...config import Settings
from .prompts import load_prompt, render
from .schemas import PartyClustering

# corporate suffixes / honorifics stripped when normalising a name for blocking
_NOISE = {
    "ltd", "limited", "pvt", "private", "llp", "inc", "corp", "corporation",
    "co", "company", "m/s", "ms", "mr", "mrs", "smt", "sri", "shri", "dr",
    "the", "and", "&",
}


# Bare positional / role labels are NOT identities — "2nd Respondent" in one document
# may be a different entity than "2nd Respondent" in another, so they must never be
# coreferenced. Matches only labels that are ENTIRELY such a reference (a proper name
# or specific office title — "The District Collector, Bangalore" — does NOT match).
_ROLE = (
    r"(?:respondents?|petitioners?|appellants?|applicants?|complainants?|"
    r"defendants?|plaintiffs?|claimants?|parties|party|opposite\s+party|opp\.?\s+party)"
)
_ORD = (
    r"(?:\d+\s*(?:st|nd|rd|th)|first|second|third|fourth|fifth|sixth|seventh|"
    r"eighth|ninth|tenth)"
)
_GENERIC_PARTY_RE = re.compile(
    rf"^(?:the\s+)?(?:{_ORD}\s+)?{_ROLE}(?:\s*no\.?\s*\d+)?"
    rf"(?:\s*(?:and|&)\s+(?:others|another|ors\.?))?$",
    re.IGNORECASE,
)


def is_generic_party_label(label: str) -> bool:
    """True if the label is only a positional/role reference (e.g. "1st Respondent",
    "Petitioners", "the Respondent") — such nodes are excluded from coreference."""
    cleaned = re.sub(r"[\s.,;:]+$", "", (label or "").strip())
    return bool(_GENERIC_PARTY_RE.match(cleaned))


def normalize_name(name: str) -> str:
    """Lowercase, drop punctuation + corporate/honorific noise words, collapse
    whitespace. Used only for BLOCKING (grouping likely-matches together) — the
    LLM makes the actual identity call, so this can be lossy."""
    tokens = re.sub(r"[^\w\s]", " ", (name or "").lower()).split()
    kept = [t for t in tokens if t not in _NOISE and len(t) > 1]
    return " ".join(kept or tokens)  # fall back to raw tokens if all were noise


def block_parties(names: list[str], max_batch: int) -> list[list[int]]:
    """Partition party indices into blocks of <= max_batch. Common case (few
    parties) → one block. Otherwise group by the first significant token so
    likely-matching names land in the same block, then pack groups to size."""
    idx = list(range(len(names)))
    if len(idx) <= max_batch:
        return [idx] if idx else []

    groups: dict[str, list[int]] = {}
    for i in idx:
        norm = normalize_name(names[i])
        key = norm.split()[0] if norm else ""
        groups.setdefault(key, []).append(i)

    blocks: list[list[int]] = []
    cur: list[int] = []
    for key in sorted(groups):
        members = groups[key]
        # a single over-large group is split across blocks (rare)
        for start in range(0, len(members), max_batch):
            chunk = members[start:start + max_batch]
            if len(cur) + len(chunk) > max_batch and cur:
                blocks.append(cur)
                cur = []
            cur.extend(chunk)
    if cur:
        blocks.append(cur)
    return blocks


def format_party_list(views: list[dict]) -> str:
    """Render party nodes as a numbered list for the prompt. `views` are ordered;
    the 1-based position is the local index the LLM references."""
    lines = []
    for i, v in enumerate(views, start=1):
        kind = v.get("kind") or "?"
        seen = v.get("seen") or ""
        seen_txt = f" — seen in: {seen}" if seen else ""
        lines.append(f"[{i}] {v['label']} ({kind}){seen_txt}")
    return "\n".join(lines)


def cluster_parties(
    views: list[dict],
    case_context: str,
    gemini_tool,  # type: ignore[no-untyped-def]
    settings: Settings,
) -> PartyClustering:
    """LLM confirm step for ONE block. Returns empty clustering on failure/malformed
    (non-fatal — the block simply yields no merges this pass)."""
    from ..tools.base import ToolError
    from ..tools.gemini import GeminiRequest

    if len(views) < 2:
        return PartyClustering()
    prompt = load_prompt("merge_parties")
    user = render(
        prompt["user"],
        case_context=case_context,
        party_list=format_party_list(views),
    )
    try:
        result = gemini_tool.run(
            GeminiRequest(
                system=prompt["system"],
                user=user,
                model=settings.graph_merge_model,
                temperature=0.0,
                max_output_tokens=8192,
                response_schema=PartyClustering,
            )
        )
    except ToolError:
        return PartyClustering()
    try:
        return PartyClustering.model_validate(result.data)
    except Exception:  # noqa: BLE001 - malformed response is non-fatal
        return PartyClustering()


@dataclass
class MergeOp:
    """A validated instruction: fold `loser_ids` into `canonical_id`."""

    canonical_id: str
    loser_ids: list[str]
    canonical_name: str = ""
    reason: str = ""
    confidence: float = 0.0
    extra: dict = field(default_factory=dict)


def resolve_merges(
    clustering: PartyClustering,
    idx_to_id: dict[int, str],
    min_confidence: float,
) -> list[MergeOp]:
    """PURE: validate LLM clusters → concrete merge ops. Drops clusters that are
    low-confidence, malformed (bad/duplicate indices, canonical not a member, <2
    members), or that reuse a node already claimed this pass (transitive merges are
    caught by the next convergence iteration, not by overlapping ops)."""
    ops: list[MergeOp] = []
    claimed: set[str] = set()
    for c in clustering.clusters:
        if c.confidence < min_confidence:
            continue
        members = list(dict.fromkeys(c.members))  # dedup, preserve order
        if len(members) < 2 or c.canonical not in members:
            continue
        if any(m not in idx_to_id for m in members):
            continue
        ids = [idx_to_id[m] for m in members]
        canonical_id = idx_to_id[c.canonical]
        if any(i in claimed for i in ids):
            continue  # a node here was already merged this pass → defer to next pass
        claimed.update(ids)
        ops.append(MergeOp(
            canonical_id=canonical_id,
            loser_ids=[i for i in ids if i != canonical_id],
            canonical_name=c.canonical_name.strip(),
            reason=c.reason.strip(),
            confidence=round(c.confidence, 4),
        ))
    return ops


def apply_merges(session, case_id, ops: list[MergeOp]) -> tuple[int, int]:  # type: ignore[no-untyped-def]
    """DB: fold losers into canonicals (reversible — losers kept, `merged_into_id`
    set) and record a `coreference` edge (loser → canonical) carrying the audit
    reason + confidence. Returns (nodes_merged, coreference_edges_added)."""
    import uuid

    from ...db.models import GraphEdge, GraphNode
    from .schemas import EDGE_COREFERENCE

    n_merged = 0
    n_edges = 0
    for op in ops:
        canonical_uuid = uuid.UUID(op.canonical_id)
        canonical = session.get(GraphNode, canonical_uuid)
        if canonical is None:
            continue
        if op.canonical_name:
            attrs = dict(canonical.attributes or {})
            attrs["canonical_name"] = op.canonical_name
            canonical.attributes = attrs
        for loser_id in op.loser_ids:
            loser_uuid = uuid.UUID(loser_id)
            loser = session.get(GraphNode, loser_uuid)
            if loser is None or loser.merged_into_id is not None:
                continue
            loser.merged_into_id = canonical_uuid
            # Flatten any chain: nodes already merged INTO this loser must re-point to
            # the new canonical, else B→A→C resolution needs multiple hops and a
            # one-hop consumer lands on a non-canonical node.
            session.query(GraphNode).filter(
                GraphNode.merged_into_id == loser_uuid
            ).update({GraphNode.merged_into_id: canonical_uuid}, synchronize_session=False)
            session.add(GraphEdge(
                case_id=case_id, edge_type=EDGE_COREFERENCE,
                source_node_id=loser.id, target_node_id=canonical_uuid,
                attributes={"reason": op.reason, "kind": "party"},
                confidence=op.confidence, source_segment_id=None,
            ))
            n_merged += 1
            n_edges += 1
    return (n_merged, n_edges)


def party_view(node, seg_label: Optional[str]) -> dict:  # type: ignore[no-untyped-def]
    """Build the compact dict the prompt/formatter consumes from a GraphNode row."""
    attrs = node.attributes or {}
    return {
        "id": str(node.id),
        "label": node.label,
        "kind": attrs.get("kind"),
        "seen": seg_label or "",
    }
