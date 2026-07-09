"""Command-line entry point for the studio backend.

    las init-db
    las create-case "Acme v. Beta"
    las add-file <case_id> /path/to/file.pdf
    las normalize <case_id>
    las annexurize <case_id>
    las show <case_id>
"""

from __future__ import annotations

import json
import pathlib
import uuid

import typer
from rich.console import Console
from rich.table import Table

from .agents.annexurization import build_annexurizer
from .agents.base import AgentContext
from .agents.graph_builder import build_graph_builder, build_party_merge
from .agents.normalizer import build_normalizer
from .agents.party_profile import build_party_profile
from .artifacts.store import ArtifactStore
from .db.models import Artifact, GraphEdge, GraphNode, Segment, SourceFile
from .db.session import create_all, session_scope
from .ingest import add_file as _add_file
from .intake import service as intake_service
from .storage import get_storage

app = typer.Typer(help="Litigation Agent Studio — backend CLI", no_args_is_help=True)
console = Console()


@app.command("init-db")
def init_db() -> None:
    """Create all database tables (dev convenience; prefer Alembic in prod)."""
    create_all()
    console.print("[green]tables created[/green]")


@app.command("serve")
def serve(host: str = "0.0.0.0", port: int = 8080) -> None:
    """Run the HTTP API (the orchestrator-driven entrypoints). Cloud Run sets $PORT."""
    import os

    import uvicorn

    uvicorn.run(
        "lit_agent_studio.api.app:app",
        host=host,
        port=int(os.environ.get("PORT", port)),
        workers=1,
    )


@app.command("create-case")
def create_case(
    name: str,
    acting_for: str = typer.Option(None, help="claimant | respondent"),
    client: str = typer.Option(None, help="your client"),
    opposing: str = typer.Option(None, help="opposing party"),
    matter_type: str = typer.Option(
        None, help="construction_epc | money_recovery | property | contract | commercial"
    ),
    forum: str = typer.Option(None, help="forum / court (optional)"),
) -> None:
    """Create a new case (optionally with intake) and print its id."""
    try:
        case_id = intake_service.create_case(
            name,
            acting_for=acting_for,
            client_party=client,
            opposing_party=opposing,
            matter_type=matter_type,
            forum=forum,
        )
    except ValueError as exc:
        console.print(f"[red]error:[/red] {exc}")
        raise typer.Exit(1) from exc
    console.print(f"case_id: [cyan]{case_id}[/cyan]")


@app.command("add-file")
def add_file(case_id: str, file_path: str) -> None:
    """Upload a local file into a case."""
    result = _add_file(uuid.UUID(case_id), file_path)
    console.print(f"source_file_id: [cyan]{result.source_file_id}[/cyan]")
    console.print(f"uri: {result.storage_uri}")


@app.command("normalize")
def normalize(case_id: str) -> None:
    """Run the Normalizer over all not-yet-normalized files in a case."""
    cid = uuid.UUID(case_id)
    ctx = AgentContext(case_id=cid, storage=get_storage(), artifacts=ArtifactStore())
    agent = build_normalizer(ctx)
    result = agent.run(ctx)
    console.print(f"[green]{result.status}[/green]: {result.stats}")


@app.command("annexurize")
def annexurize(case_id: str) -> None:
    """Split normalized files into labelled, classified document units."""
    cid = uuid.UUID(case_id)
    ctx = AgentContext(case_id=cid, storage=get_storage(), artifacts=ArtifactStore())
    agent = build_annexurizer(ctx)
    result = agent.run(ctx)
    console.print(f"[green]{result.status}[/green]: {result.stats}")


@app.command("graph")
def graph(case_id: str) -> None:
    """Build the DisputeGraph: extract parties/obligations/events per segment."""
    cid = uuid.UUID(case_id)
    ctx = AgentContext(case_id=cid, storage=get_storage(), artifacts=ArtifactStore())
    agent = build_graph_builder(ctx)
    result = agent.run(ctx)
    console.print(f"[green]{result.status}[/green]: {result.stats}")


@app.command("graph-merge")
def graph_merge(case_id: str) -> None:
    """Phase 2: coreference party nodes into canonical entities (dedup across docs)."""
    cid = uuid.UUID(case_id)
    ctx = AgentContext(case_id=cid, storage=get_storage(), artifacts=ArtifactStore())
    agent = build_party_merge(ctx)
    result = agent.run(ctx)
    console.print(f"[green]{result.status}[/green]: {result.stats}")


@app.command("graph-reset-merge")
def graph_reset_merge(case_id: str) -> None:
    """Undo Phase-2 merges (clear merged_into_id + delete coreference edges) so you can
    re-run graph-merge after tuning. Does NOT touch extracted nodes/obligations/events."""
    from .agents.graph_builder.schemas import EDGE_COREFERENCE

    cid = uuid.UUID(case_id)
    with session_scope() as session:
        n = (
            session.query(GraphNode)
            .filter(GraphNode.case_id == cid, GraphNode.merged_into_id.isnot(None))
            .update({GraphNode.merged_into_id: None}, synchronize_session=False)
        )
        e = (
            session.query(GraphEdge)
            .filter(GraphEdge.case_id == cid, GraphEdge.edge_type == EDGE_COREFERENCE)
            .delete(synchronize_session=False)
        )
    console.print(f"[green]reset[/green]: un-merged {n} node(s), deleted {e} coreference edge(s)")
    console.print("re-run [cyan]las graph-merge[/cyan] to re-cluster with the current rules")


@app.command("graph-reset-all")
def graph_reset_all(case_id: str) -> None:
    """DESTRUCTIVE: delete the whole graph (nodes + edges) AND the extractor checkpoint
    for a case, so `las graph` re-extracts everything from scratch. Use when re-running
    with updated extraction prompts. Does not touch NormalizedDocs/AnnexureSet/segments."""
    from .db.models import Checkpoint

    cid = uuid.UUID(case_id)
    with session_scope() as session:
        e = session.query(GraphEdge).filter(GraphEdge.case_id == cid).delete(
            synchronize_session=False
        )
        n = session.query(GraphNode).filter(GraphNode.case_id == cid).delete(
            synchronize_session=False
        )
        c = (
            session.query(Checkpoint)
            .filter(Checkpoint.case_id == cid, Checkpoint.agent_name == "graph_builder")
            .delete(synchronize_session=False)
        )
    console.print(
        f"[green]wiped[/green]: {n} node(s), {e} edge(s), {c} checkpoint(s). "
        "re-run [cyan]las graph[/cyan] for a fresh extraction."
    )


@app.command("profile")
def profile(case_id: str) -> None:
    """Precursor #5: build a PartyProfile for each canonical party in the graph."""
    cid = uuid.UUID(case_id)
    ctx = AgentContext(case_id=cid, storage=get_storage(), artifacts=ArtifactStore())
    agent = build_party_profile(ctx)
    result = agent.run(ctx)
    console.print(f"[green]{result.status}[/green]: {result.stats}")


@app.command("profile-show")
def profile_show(case_id: str) -> None:
    """Show the current PartyProfiles — type, status, signing authority, gaps per party."""
    from .agents.party_profile.schemas import PartyProfiles

    cid = uuid.UUID(case_id)
    with session_scope() as session:
        profiles = ArtifactStore().get_current(
            session, case_id=cid, artifact_type="PartyProfiles", model_cls=PartyProfiles,
        )
    if profiles is None:
        console.print("[yellow]no PartyProfiles yet — run `las profile`[/yellow]")
        return
    for w in profiles.warnings:
        console.print(f"[yellow]⚠ {w}[/yellow]")

    table = Table(title=f"Party profiles ({profiles.party_count})")
    table.add_column("party", overflow="fold")
    table.add_column("type")
    table.add_column("can bind")
    table.add_column("registration/status", overflow="fold")
    table.add_column("gaps", justify="right")
    table.add_column("conf")
    for p in sorted(profiles.profiles, key=lambda x: x.name.lower()):
        bits: list[str] = []
        for x in (p.registration_status, p.special_status):
            x = (x or "").strip()
            if x and x.lower().rstrip(".") != "none stated in the evidence" and x not in bits:
                bits.append(x)
        status = "; ".join(bits) or "—"
        table.add_row(
            p.name[:40], p.entity_type, p.can_bind, status[:50],
            str(len(p.gaps)), f"{p.confidence:.2f}",
        )
    console.print(table)


@app.command("profile-reset")
def profile_reset(case_id: str) -> None:
    """Clear the Party Profile checkpoint so `las profile` re-profiles every party from
    scratch (e.g. after a prompt change). Does not touch the graph."""
    from .db.models import Checkpoint

    cid = uuid.UUID(case_id)
    with session_scope() as session:
        c = (
            session.query(Checkpoint)
            .filter(Checkpoint.case_id == cid, Checkpoint.agent_name == "party_profile")
            .delete(synchronize_session=False)
        )
    console.print(
        f"[green]reset[/green]: cleared {c} profile checkpoint(s). "
        "re-run [cyan]las profile[/cyan]."
    )


@app.command("graph-show")
def graph_show(case_id: str) -> None:
    """Summarise the current DisputeGraph — node/edge counts by type (+ merge state)."""
    from collections import Counter

    cid = uuid.UUID(case_id)
    with session_scope() as session:
        nodes = session.query(GraphNode).filter(GraphNode.case_id == cid).all()
        edges = session.query(GraphEdge).filter(GraphEdge.case_id == cid).all()

    merged = sum(1 for n in nodes if n.merged_into_id is not None)
    canonical = len(nodes) - merged
    ntable = Table(title=f"Nodes ({len(nodes)} total; {canonical} canonical, {merged} merged)")
    ntable.add_column("node_type")
    ntable.add_column("total", justify="right")
    ntable.add_column("canonical", justify="right")  # after Phase 2 coreference
    by_type: Counter = Counter(n.node_type for n in nodes)
    canon_by_type: Counter = Counter(n.node_type for n in nodes if n.merged_into_id is None)
    for t, c in sorted(by_type.items()):
        ntable.add_row(t, str(c), str(canon_by_type.get(t, 0)))
    console.print(ntable)

    etable = Table(title=f"Edges ({len(edges)})")
    etable.add_column("edge_type")
    etable.add_column("count", justify="right")
    for t, c in sorted(Counter(e.edge_type for e in edges).items()):
        etable.add_row(t, str(c))
    console.print(etable)


@app.command("graph-dump")
def graph_dump(case_id: str, out: str = "./las_dump") -> None:
    """Dump the full DisputeGraph to JSON (labels, confidence, provenance, merge map,
    warnings) so you can inspect what extraction actually produced.

    Also prints party clusters — each canonical party with the aliases merged into it
    — which is the quickest way to eyeball whether coreference did the right thing.
    """
    cid = uuid.UUID(case_id)
    out_dir = pathlib.Path(out) / case_id
    out_dir.mkdir(parents=True, exist_ok=True)

    with session_scope() as session:
        nodes = session.query(GraphNode).filter(GraphNode.case_id == cid).all()
        edges = session.query(GraphEdge).filter(GraphEdge.case_id == cid).all()
        art = (
            session.query(Artifact)
            .filter(
                Artifact.case_id == cid,
                Artifact.artifact_type == "DisputeGraph",
                Artifact.is_current.is_(True),
            )
            .one_or_none()
        )
        warnings = (art.payload.get("warnings", []) if art else [])

        by_id = {n.id: n for n in nodes}
        payload = {
            "case_id": case_id,
            "node_count": len(nodes),
            "edge_count": len(edges),
            "warnings": warnings,
            "nodes": [
                {
                    "id": str(n.id), "type": n.node_type, "label": n.label,
                    "confidence": n.confidence, "attributes": n.attributes,
                    "source_pages": n.source_pages,
                    "source_segment_id": str(n.source_segment_id) if n.source_segment_id else None,
                    "merged_into_id": str(n.merged_into_id) if n.merged_into_id else None,
                }
                for n in nodes
            ],
            "edges": [
                {
                    "type": e.edge_type, "source": str(e.source_node_id),
                    "target": str(e.target_node_id), "confidence": e.confidence,
                    "attributes": e.attributes,
                }
                for e in edges
            ],
        }
        path = out_dir / "DisputeGraph.json"
        path.write_text(json.dumps(payload, indent=2, ensure_ascii=False, default=str))

        # party clusters: canonical → the aliases folded into it
        clusters: dict = {}
        for n in nodes:
            if n.node_type != "party" or n.merged_into_id is not None:
                continue
            clusters[n.id] = []
        for n in nodes:
            if n.node_type == "party" and n.merged_into_id is not None:
                clusters.setdefault(n.merged_into_id, []).append(n.label)

    console.print(f"[green]wrote[/green] {path}")
    if warnings:
        console.print("[yellow]⚠ warnings:[/yellow]")
        for w in warnings:
            console.print(f"  {w}")

    ptable = Table(title=f"Party clusters ({len(clusters)} canonical parties)")
    ptable.add_column("canonical", overflow="fold")
    ptable.add_column("aliases merged in", overflow="fold")
    for cid_node, aliases in sorted(
        clusters.items(), key=lambda kv: len(kv[1]), reverse=True
    ):
        canonical = by_id.get(cid_node)
        name = (canonical.attributes or {}).get("canonical_name") or (
            canonical.label if canonical else str(cid_node)
        )
        ptable.add_row(name, ", ".join(aliases) if aliases else "—")
    console.print(ptable)


@app.command("segments")
def segments(case_id: str) -> None:
    """List the document segments produced by Annexurization for a case."""
    cid = uuid.UUID(case_id)
    with session_scope() as session:
        rows = (
            session.query(Segment)
            .filter(Segment.case_id == cid)
            .order_by(Segment.source_file_id, Segment.seq)
            .all()
        )
        table = Table(title="Segments")
        table.add_column("label", overflow="fold")
        table.add_column("pages")
        table.add_column("category")
        table.add_column("conf")
        table.add_column("standalone")
        table.add_column("status")
        for s in rows:
            cat = f"{s.category_key or '-'}/{s.sub_category_key or '-'}"
            standalone = s.standalone_kind if s.is_standalone_legal_item else "-"
            table.add_row(
                (s.short_name or s.label)[:50],
                f"{s.start_page}-{s.end_page}",
                cat,
                f"{s.detection_confidence:.2f}",
                standalone or "-",
                s.enrich_status,
            )
        console.print(table)


@app.command("cases")
def cases() -> None:
    """List all cases (id, name, created) so you can find a case id."""
    from .db.models import Case

    with session_scope() as session:
        rows = session.query(Case).order_by(Case.created_at.desc()).all()
        table = Table(title="Cases")
        table.add_column("case_id", overflow="fold")
        table.add_column("name")
        table.add_column("created")
        for c in rows:
            table.add_row(str(c.id), c.name, c.created_at.strftime("%Y-%m-%d %H:%M"))
        console.print(table)


@app.command("dump")
def dump(case_id: str, out: str = "./las_dump") -> None:
    """Export current NormalizedDocs + AnnexureSet artifacts to JSON for inspection.

    Lets you see exactly what happened to each PDF: extracted text, page map
    (char offsets + per-page confidence/method), PDF outline, detected
    boundaries, classifications, summaries, and stand-alone flags.
    """
    cid = uuid.UUID(case_id)
    out_dir = pathlib.Path(out) / case_id
    out_dir.mkdir(parents=True, exist_ok=True)
    written = []
    with session_scope() as session:
        rows = (
            session.query(Artifact)
            .filter(
                Artifact.case_id == cid,
                Artifact.artifact_type.in_(("NormalizedDocs", "AnnexureSet")),
                Artifact.is_current.is_(True),
            )
            .all()
        )
        for a in rows:
            payload = a.payload
            # NormalizedDocs text lives in GCS — refill it so the dump is complete.
            if a.artifact_type == "NormalizedDocs":
                from .agents.normalizer.schemas import NormalizedDocs
                from .agents.normalizer.textio import hydrate

                doc = NormalizedDocs.model_validate(a.payload)
                hydrate(doc, get_storage())
                payload = doc.model_dump(mode="json")
            fname = payload.get("original_filename", str(a.source_file_id))
            safe = "".join(c if c.isalnum() or c in "-_." else "_" for c in fname)
            path = out_dir / f"{safe}.{a.artifact_type}.json"
            path.write_text(json.dumps(payload, indent=2, ensure_ascii=False))
            written.append(str(path))
    if written:
        console.print("[green]wrote:[/green]")
        for w in written:
            console.print(f"  {w}")
    else:
        console.print("[yellow]no artifacts found for this case[/yellow]")


@app.command("show")
def show(case_id: str) -> None:
    """Show files and NormalizedDocs summaries for a case."""
    cid = uuid.UUID(case_id)
    with session_scope() as session:
        files = session.query(SourceFile).filter(SourceFile.case_id == cid).all()
        ftable = Table(title="Source files")
        ftable.add_column("filename")
        ftable.add_column("status")
        ftable.add_column("sha256", overflow="fold")
        for f in files:
            ftable.add_row(f.original_filename, f.status, f.content_sha256[:12])
        console.print(ftable)

        arts = (
            session.query(Artifact)
            .filter(
                Artifact.case_id == cid,
                Artifact.artifact_type == "NormalizedDocs",
                Artifact.is_current.is_(True),
            )
            .all()
        )
        atable = Table(title="NormalizedDocs")
        atable.add_column("file")
        atable.add_column("type")
        atable.add_column("pages")
        atable.add_column("mean conf")
        atable.add_column("weakest pg")  # the worst page — the trust signal
        atable.add_column("low-conf pgs")
        atable.add_column("review")
        atable.add_column("langs")
        for a in arts:
            p = a.payload
            langs = ", ".join(f"{x['language']}:{x['share']}" for x in p.get("languages", []))
            mean = p.get("mean_text_confidence", p.get("quality_score"))
            weakest = p.get("weakest_page_confidence")
            n_low = len(p.get("low_confidence_pages", []))
            pages = p.get("page_count", 0)
            review = "[yellow]⚠ review[/yellow]" if p.get("needs_review") else "-"
            atable.add_row(
                p.get("original_filename", ""),
                p.get("detected_file_type", ""),
                str(pages),
                f"{mean:.2f}" if mean is not None else "-",
                f"{weakest:.2f}" if weakest is not None else "-",
                f"{n_low}/{pages}" if pages else str(n_low),
                review,
                langs or "-",
            )
        console.print(atable)


if __name__ == "__main__":
    app()
