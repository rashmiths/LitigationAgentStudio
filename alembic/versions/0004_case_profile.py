"""case intake: case_profiles

Revision ID: 0004_case_profile
Revises: 0003_artifact_current_unique
Create Date: 2026-06-30
"""
from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = "0004_case_profile"
down_revision: Union[str, None] = "0003_artifact_current_unique"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "case_profiles",
        sa.Column("case_id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("acting_for", sa.String(length=32), nullable=True),
        sa.Column("client_party", sa.String(length=512), nullable=True),
        sa.Column("opposing_party", sa.String(length=512), nullable=True),
        sa.Column("matter_type", sa.String(length=64), nullable=True),
        sa.Column("forum", sa.String(length=512), nullable=True),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["case_id"], ["cases.id"], ondelete="CASCADE"),
    )


def downgrade() -> None:
    op.drop_table("case_profiles")
