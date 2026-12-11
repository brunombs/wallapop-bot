"""Optional city per search, overriding the instance's

Revision ID: 036
Revises: 035
"""
import sqlalchemy as sa
from alembic import op

revision = "036"
down_revision = "035"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "searches",
        sa.Column("centro_nome", sa.String(120), nullable=False, server_default=""),
    )
    op.add_column("searches", sa.Column("centro_lat", sa.Float(), nullable=True))
    op.add_column("searches", sa.Column("centro_lon", sa.Float(), nullable=True))


def downgrade() -> None:
    for coluna in ("centro_lon", "centro_lat", "centro_nome"):
        op.drop_column("searches", coluna)
