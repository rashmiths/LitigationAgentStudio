# Litigation Agent Studio — Backend

A workflow studio for litigators, built from small, composable **agent blocks**.
Each agent is a single-purpose worker: a fixed task, a set of tools, a loop that
runs until the task is done, **no sub-agents**, and typed data **artifacts**
passed to the next agent.

This package is the **shared foundation** plus the first precursor agent, the
**Normalizer**.

## Pipeline position

```
PRECURSORS:  Normalizer → Counsel-Query → Annexurization → Graph Builder →
             Party Profile → Relevant-Law Finder → Timeline → Gap & Confidence
             → Counsel Gate 1 → Ground Truth → Law Side → Counsel Gate 2 → Drafting
```

Only the **Normalizer** is implemented so far. The foundation it sits on
(artifact framework, agent/tool base classes, DB + object storage) is designed
to be reused by all 24 agents.

## What the Normalizer does

> Turn every uploaded file into clean, machine-readable text with a map of which
> text came from which page.

- Detects the file type (digital PDF / scanned PDF / mixed / image / email /
  docx / xlsx / pptx / text).
- Extracts the embedded text layer where present (high-confidence, "direct read")
  and runs **Google Document AI OCR** page-by-page where it isn't.
- **Retries** low-confidence pages at a higher render DPI with premium OCR.
- Cleans text conservatively (NFC, de-hyphenation, whitespace) without rewriting
  content.
- Detects the **language mix** per page (script-aware; English + Indian scripts).
- Emits a **page map**: every page records `char_start`/`char_end` offsets into
  `full_text`, so any span traces back to its source page (and, for emails, to
  the body or a named attachment).
- Produces one **`NormalizedDocs`** artifact per file, with a quality score.

Output type: [`NormalizedDocs`](src/lit_agent_studio/agents/normalizer/schemas.py).
Consumed next by Annexurization.

## Architecture

This repository **is** the backend (a TS API layer / frontend will live in their
own repos).

```
pyproject.toml         # package + tooling config
alembic.ini            # migration config (DB URL injected from app settings)
alembic/               # migration environment + versions/
src/lit_agent_studio/
  config.py            # env-driven settings
  db/                  # SQLAlchemy models + session (Postgres)
  storage/             # ObjectStorage interface + GCS impl + key layout
  artifacts/           # typed-artifact base + Postgres-backed ArtifactStore
  agents/
    base.py            # Agent base: fixed task, tools, loop, NO sub-agents
    tools/             # file_read, ocr (Document AI), language_detect, gemini (Vertex)
    normalizer/        # schemas, extractors (pdf/image/email/office), agent
    annexurization/    # taxonomy, signals, detect, reconcile, enrich, 3-step agent, prompts/
  checkpoints.py       # generic resumable checkpoint (deep-merge JSON)
  ingest.py            # create case + register uploaded files
  cli.py               # `las` command-line entry point
tests/                 # pure-logic unit tests (no cloud needed)
```

### Agents built so far

- **Normalizer** (#1) → `NormalizedDocs` (clean text + page map + outline + quality).
- **Annexurization** (#3) → `AnnexureSet` (labelled, classified document units,
  with stand-alone legal items flagged). Reuses the Normalizer's OCR/text/page
  images — **no re-OCR**. Boundary detection = PDF outline + cover-page heuristics
  + email-origin splits + a windowed **Gemini 2.5 Pro** vote, reconciled into a
  lossless page partition; enrichment labels each segment with **Gemini 2.5 Flash**
  against a swappable, domain-neutral taxonomy. Runs per file in 3 idempotent,
  **checkpointed** steps so a 10K-page bundle resumes from where it failed.

### Design invariants (from the studio spec)

1. **Two-mode reconstruction + confidence propagation** — native/parsed text is
   confidence ~1.0; OCR text carries the engine's confidence. The
   `ExtractionMethod` + `confidence` on each page travel downstream.
2. **No sub-agents** — agents receive tools and a context, never an agent
   factory. Nothing in the base class can construct or run another agent.
3. **Typed artifacts only** — agents communicate through `ArtifactStore`,
   which version-chains artifacts so incremental re-runs replace cleanly.

## Setup

Requires Python 3.9+, a Postgres database, a GCS bucket, and a Google
Document AI **Document OCR** processor.

```bash
python -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
cp .env.example .env        # then fill in the values
```

Fill in `.env`:

- `DATABASE_URL` — Postgres (psycopg v3 URL).
- `GOOGLE_APPLICATION_CREDENTIALS` — service-account JSON with Document AI +
  Storage access; `GCP_PROJECT_ID`.
- `DOCAI_LOCATION` (`us` or `eu` — Document AI has no India region) and
  `DOCAI_OCR_PROCESSOR_ID` (create a *Document OCR* processor in the console).
- `GCS_BUCKET` for raw uploads + rendered page images.
- `OCR_LANGUAGE_HINTS` — defaults to English + the major Indian scripts.

## Database migrations (Alembic)

The schema is managed by Alembic. `env.py` injects `DATABASE_URL` from app
settings, so there is no URL in `alembic.ini`.

```bash
alembic upgrade head          # apply migrations (creates the schema)
alembic downgrade -1          # roll back one
alembic revision --autogenerate -m "add foo"   # after editing ORM models
alembic upgrade head --sql    # preview SQL without touching a DB
```

`las init-db` exists as a quick dev shortcut (`create_all`), but **Alembic is the
source of truth** — use `alembic upgrade head` everywhere that matters.

## Usage

```bash
alembic upgrade head                         # create/upgrade the schema
CASE=$(las create-case "Acme v. Beta")       # prints case_id
las add-file <case_id> /path/to/bundle.pdf   # upload a file into the case
las normalize <case_id>                      # run the Normalizer (incremental)
las annexurize <case_id>                     # split into labelled document units
las segments <case_id>                       # inspect the document segments
las show <case_id>                           # inspect files + NormalizedDocs
```

Re-running `normalize` only processes files not yet normalized, so newly added
uploads are picked up automatically.

## Tests

Pure-logic tests (sniffing, cleaning, language detection, schema/page-map) run
without any cloud access:

```bash
pytest
```

OCR, storage, and DB integration require live GCP + Postgres and are exercised
through the CLI.
