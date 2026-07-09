"""Application configuration, loaded once from the environment / .env file."""

from __future__ import annotations

from functools import lru_cache

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Typed settings sourced from environment variables (see `.env.example`)."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # ── Postgres ────────────────────────────────────────────────────────────
    # Mode A (local / direct): used when no Cloud SQL instance is configured.
    database_url: str = Field(
        default="postgresql+psycopg://las:las@localhost:5432/lit_agent_studio",
        alias="DATABASE_URL",
    )

    # Mode B (GCP Cloud SQL, IAM auth, no password): used when the instance
    # connection name is set. Connects via the Cloud SQL Python Connector (pg8000).
    cloud_sql_instance_connection_name: str = Field(
        default="", alias="CLOUD_SQL_INSTANCE_CONNECTION_NAME"
    )  # "project:region:instance"
    cloud_sql_database: str = Field(default="lit_agent_studio", alias="CLOUD_SQL_DATABASE")
    cloud_sql_iam_user: str = Field(default="", alias="CLOUD_SQL_IAM_USER")
    cloud_sql_ip_type: str = Field(default="public", alias="CLOUD_SQL_IP_TYPE")  # public|private

    @property
    def use_cloud_sql(self) -> bool:
        return bool(self.cloud_sql_instance_connection_name)

    # ── Google Cloud ────────────────────────────────────────────────────────
    gcp_project_id: str = Field(default="", alias="GCP_PROJECT_ID")
    google_application_credentials: str = Field(
        default="", alias="GOOGLE_APPLICATION_CREDENTIALS"
    )

    # ── Document AI ─────────────────────────────────────────────────────────
    docai_location: str = Field(default="us", alias="DOCAI_LOCATION")
    docai_ocr_processor_id: str = Field(default="", alias="DOCAI_OCR_PROCESSOR_ID")
    docai_ocr_processor_version: str = Field(
        default="", alias="DOCAI_OCR_PROCESSOR_VERSION"
    )

    # ── Object storage ──────────────────────────────────────────────────────
    gcs_bucket: str = Field(default="", alias="GCS_BUCKET")
    gcs_prefix: str = Field(default="cases", alias="GCS_PREFIX")

    # ── Normalizer tuning ───────────────────────────────────────────────────
    ocr_confidence_threshold: float = Field(
        default=0.70, alias="OCR_CONFIDENCE_THRESHOLD"
    )
    ocr_render_dpi: int = Field(default=200, alias="OCR_RENDER_DPI")
    ocr_retry_render_dpi: int = Field(default=350, alias="OCR_RETRY_RENDER_DPI")
    # Pages are OCR'd concurrently (Document AI calls are network-bound).
    ocr_workers: int = Field(default=8, alias="OCR_WORKERS")
    # A PDF page with a real text layer is taken DIRECTLY only if its raster-image
    # coverage is below this fraction; at/above it the page is OCR'd (so a typed
    # page with a pasted scan/figure isn't read text-only). Logos/signatures sit
    # well below 0.15.
    ocr_image_coverage_threshold: float = Field(
        default=0.15, alias="OCR_IMAGE_COVERAGE_THRESHOLD"
    )
    # LLM-vision escalation: if a page's OCR confidence is still below this after
    # the retry, send the page image to Gemini vision (handwriting/stamps/garbled).
    llm_ocr_conf_threshold: float = Field(default=0.50, alias="LLM_OCR_CONF_THRESHOLD")
    # Per-document cap on LLM-vision escalations (bounds cost on bad scans).
    llm_ocr_max_pages: int = Field(default=50, alias="LLM_OCR_MAX_PAGES")
    gemini_vision_model: str = Field(default="gemini-2.5-pro", alias="GEMINI_VISION_MODEL")
    ocr_language_hints: str = Field(
        default="en,hi,kn,ta,te,mr,bn,gu,pa,ml,or", alias="OCR_LANGUAGE_HINTS"
    )

    # ── Vertex AI Gemini (Annexurization detection + enrichment) ────────────
    vertex_location: str = Field(default="us-central1", alias="VERTEX_LOCATION")
    gemini_boundary_model: str = Field(
        default="gemini-2.5-pro", alias="GEMINI_BOUNDARY_MODEL"
    )
    gemini_enrich_model: str = Field(
        default="gemini-2.5-flash", alias="GEMINI_ENRICH_MODEL"
    )

    # ── Annexurization tunables (reference defaults) ────────────────────────
    annex_detect_window: int = Field(default=40, alias="ANNEX_DETECT_WINDOW")
    annex_detect_context: int = Field(default=5, alias="ANNEX_DETECT_CONTEXT")
    # Concurrency (from the reference spec): 8 boundary windows on Gemini Pro,
    # 12 enrichment calls on Gemini Flash.
    annex_detect_workers: int = Field(default=8, alias="ANNEX_DETECT_WORKERS")
    annex_enrich_concurrency: int = Field(default=12, alias="ANNEX_ENRICH_CONCURRENCY")
    annex_detect_chars_per_page: int = Field(
        default=2200, alias="ANNEX_DETECT_CHARS_PER_PAGE"
    )
    annex_weak_ocr_conf: float = Field(default=0.5, alias="ANNEX_WEAK_OCR_CONF")
    annex_weak_ocr_minchars: int = Field(default=40, alias="ANNEX_WEAK_OCR_MINCHARS")
    annex_label_max_pages: int = Field(default=15, alias="ANNEX_LABEL_MAX_PAGES")
    annex_label_tail_pages: int = Field(default=3, alias="ANNEX_LABEL_TAIL_PAGES")
    annex_taxonomy_profile: str = Field(
        default="general", alias="ANNEX_TAXONOMY_PROFILE"
    )

    # ── Graph Builder ────────────────────────────────────────────────────────
    # Extraction is the ground truth → default to the stronger model; downgrade to
    # flash for cost if needed.
    graph_extract_model: str = Field(default="gemini-2.5-pro", alias="GRAPH_EXTRACT_MODEL")
    graph_extract_workers: int = Field(default=8, alias="GRAPH_EXTRACT_WORKERS")
    # Window size (chars) for extraction. A segment larger than this is processed IN
    # PARTS — split into page-aligned windows of this size (1-page overlap), each
    # extracted, then the fragments merged. Nothing is dropped; this only bounds how
    # much text one LLM call sees (cost/latency/quality). ~120k chars ≈ 40 pages.
    graph_extract_max_chars: int = Field(default=120000, alias="GRAPH_EXTRACT_MAX_CHARS")
    # A segment whose extraction fails (LLM error after Gemini's own retries, or an
    # unparseable response) is retried on later runs up to this many attempts, then
    # surfaced as a DisputeGraph warning for the lawyer — never silently dropped.
    graph_extract_max_attempts: int = Field(default=3, alias="GRAPH_EXTRACT_MAX_ATTEMPTS")

    # Phase 2 merge (coreference). Merge is legally load-bearing → strong model,
    # high-precision threshold (leave unmerged rather than merge wrongly). Parties
    # are few, so the whole list is clustered in one LLM call up to this batch size;
    # larger sets are fuzzy pre-chunked first.
    graph_merge_model: str = Field(default="gemini-2.5-pro", alias="GRAPH_MERGE_MODEL")
    graph_merge_max_batch: int = Field(default=60, alias="GRAPH_MERGE_MAX_BATCH")
    graph_merge_min_confidence: float = Field(
        default=0.75, alias="GRAPH_MERGE_MIN_CONFIDENCE"
    )

    # ── Party Profile (precursor #5) ─────────────────────────────────────────
    # One profile per canonical party. Type + involvement come from the graph (already
    # extracted); registration/authority come from re-reading only the party's few KEY
    # documents (ranked by graph involvement) — NOT every segment it appears in.
    party_profile_model: str = Field(default="gemini-2.5-pro", alias="PARTY_PROFILE_MODEL")
    party_profile_workers: int = Field(default=8, alias="PARTY_PROFILE_WORKERS")
    # How many top-ranked key documents to re-read per party (full fidelity, no haystack).
    party_profile_max_segments: int = Field(default=5, alias="PARTY_PROFILE_MAX_SEGMENTS")
    # Safety cap on the concatenated key-doc text; excess truncated + warned (rare — the
    # key-doc selection already keeps this small).
    party_profile_max_chars: int = Field(default=120000, alias="PARTY_PROFILE_MAX_CHARS")
    party_profile_max_attempts: int = Field(default=3, alias="PARTY_PROFILE_MAX_ATTEMPTS")

    # ── Misc ────────────────────────────────────────────────────────────────
    log_level: str = Field(default="INFO", alias="LOG_LEVEL")

    @property
    def language_hints(self) -> list[str]:
        """OCR language hints as a clean list of BCP-47 codes."""
        return [h.strip() for h in self.ocr_language_hints.split(",") if h.strip()]

    @property
    def docai_processor_path(self) -> str:
        """Fully-qualified Document AI processor resource name."""
        return (
            f"projects/{self.gcp_project_id}"
            f"/locations/{self.docai_location}"
            f"/processors/{self.docai_ocr_processor_id}"
        )


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return a cached Settings instance."""
    return Settings()
