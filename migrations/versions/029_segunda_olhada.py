"""Tabela segunda_olhada: o que a segunda olhada (modo sombra) teria vetado

DDL congelado, fotografia de app/models.py na data desta revisao.
Nunca importar app.models aqui: revisao e fotografia, nao referencia viva.

Revision ID: 029
Revises: 028
"""
import sqlalchemy as sa
from alembic import op

revision = "029"
down_revision = "028"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "segunda_olhada",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("listing_id", sa.String(), nullable=False),
        sa.Column("analysis_id", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(length=8), nullable=False),
        sa.Column("tentativas", sa.Integer(), nullable=False),
        sa.Column("modelo", sa.String(), nullable=True),
        sa.Column("fotos", sa.Integer(), nullable=False),
        sa.Column("achados", sa.Text(), nullable=False),
        sa.Column("motivos", sa.String(), nullable=False),
        sa.Column("resumo", sa.Text(), nullable=False),
        sa.Column("olhado_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["listing_id"], ["listings.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_segunda_olhada_analysis_id", "segunda_olhada",
                    ["analysis_id"], unique=True)
    op.create_index("ix_segunda_olhada_listing_id", "segunda_olhada",
                    ["listing_id"])


def downgrade() -> None:
    op.drop_table("segunda_olhada")
