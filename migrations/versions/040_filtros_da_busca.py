"""Add per-search structured filters column

Revision ID: 040
Revises: 039
"""

import sqlalchemy as sa
from alembic import op

revision = "040"
down_revision = "039"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "searches",
        sa.Column("filtros", sa.Text(), nullable=False, server_default=""),
    )


def downgrade() -> None:
    op.drop_column("searches", "filtros")
