"""HTTP layer — thin entrypoints exposing the agent steps over HTTP.

This is the deploy glue that lets an orchestrator (Cloud Workflows / Cloud Tasks)
drive the pipeline: each endpoint wraps an existing agent step. The hard parts
(checkpointing, resume, idempotency, fan-out) live in the agents — handlers here
are intentionally a few lines each.
"""

# NOTE: do NOT `from .app import app` here — it would shadow the `app` submodule
# (name collision). The ASGI target is `lit_agent_studio.api.app:app`.
