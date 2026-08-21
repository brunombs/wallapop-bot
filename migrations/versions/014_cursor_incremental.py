"""cursor_incremental: searches ganha horizonte persistente separado

Revision ID: 014
Revises: 013
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "014"
down_revision = "013"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("searches") as batch:
        batch.add_column(sa.Column("incremental_sweep_cursor", sa.Text(),
                                   nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("searches") as batch:
        batch.drop_column("incremental_sweep_cursor")
