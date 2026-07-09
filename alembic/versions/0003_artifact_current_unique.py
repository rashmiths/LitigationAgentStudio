"""enforce one current artifact per (case, type, file)

Revision ID: 0003_artifact_current_unique
Revises: 0002_segments_checkpoints
Create Date: 2026-06-30
"""
from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0003_artifact_current_unique"
down_revision: Union[str, None] = "0002_segments_checkpoints"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # Partial unique indexes: at most one is_current row per (case, type, file).
    # Assumes no existing duplicate-current rows (true given ArtifactStore.save()
    # always supersedes the prior current row in one transaction).
    op.create_index(
        "uq_artifact_current_per_file",
        "artifacts",
        ["case_id", "artifact_type", "source_file_id"],
        unique=True,
        postgresql_where=sa.text("is_current AND source_file_id IS NOT NULL"),
    )
    op.create_index(
        "uq_artifact_current_case_level",
        "artifacts",
        ["case_id", "artifact_type"],
        unique=True,
        postgresql_where=sa.text("is_current AND source_file_id IS NULL"),
    )


def downgrade() -> None:
    op.drop_index("uq_artifact_current_case_level", table_name="artifacts")
    op.drop_index("uq_artifact_current_per_file", table_name="artifacts")
