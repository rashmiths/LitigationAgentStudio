"""annexurization: segments + checkpoints

Revision ID: 0002_segments_checkpoints
Revises: 0001_initial
Create Date: 2026-06-29
"""
from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = "0002_segments_checkpoints"
down_revision: Union[str, None] = "0001_initial"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "segments",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("case_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("source_file_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("seq", sa.Integer(), nullable=False),
        sa.Column("label", sa.String(length=512), nullable=False),
        sa.Column("start_page", sa.Integer(), nullable=False),
        sa.Column("end_page", sa.Integer(), nullable=False),
        sa.Column("detection_confidence", sa.Float(), nullable=False),
        sa.Column("title", sa.String(length=512), nullable=True),
        sa.Column("is_phantom", sa.Boolean(), nullable=False),
        sa.Column("origin", sa.String(length=255), nullable=False),
        sa.Column("enrich_status", sa.String(length=16), nullable=False),
        sa.Column("short_name", sa.String(length=512), nullable=True),
        sa.Column("category_key", sa.String(length=128), nullable=True),
        sa.Column("sub_category_key", sa.String(length=128), nullable=True),
        sa.Column("classification_confidence", sa.Float(), nullable=True),
        sa.Column("summary", sa.Text(), nullable=True),
        sa.Column("is_standalone_legal_item", sa.Boolean(), nullable=False),
        sa.Column("standalone_kind", sa.String(length=128), nullable=True),
        sa.Column("standalone_status", sa.String(length=128), nullable=True),
        sa.Column("languages", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("enrichment", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["case_id"], ["cases.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(
            ["source_file_id"], ["source_files.id"], ondelete="CASCADE"
        ),
    )
    op.create_index("ix_segments_case", "segments", ["case_id"])
    op.create_index("ix_segments_file_seq", "segments", ["source_file_id", "seq"])

    op.create_table(
        "checkpoints",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("case_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("source_file_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("agent_name", sa.String(length=128), nullable=False),
        sa.Column("data", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["case_id"], ["cases.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(
            ["source_file_id"], ["source_files.id"], ondelete="CASCADE"
        ),
        sa.UniqueConstraint(
            "agent_name", "case_id", "source_file_id", name="uq_checkpoint_scope"
        ),
    )
    op.create_index("ix_checkpoints_case_agent", "checkpoints", ["case_id", "agent_name"])


def downgrade() -> None:
    op.drop_index("ix_checkpoints_case_agent", table_name="checkpoints")
    op.drop_table("checkpoints")
    op.drop_index("ix_segments_file_seq", table_name="segments")
    op.drop_index("ix_segments_case", table_name="segments")
    op.drop_table("segments")
