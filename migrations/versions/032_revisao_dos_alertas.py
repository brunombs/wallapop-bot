"""Revisao dos alertas: colunas em notifications e tabela silencios

Onda B (12/2026). `notifications` ganha motivo do aviso, comentario do dono
e estado da foto; `silencios` guarda o anuncio abaixo do teto que nao alertou.

DDL congelado, fotografia de app/models.py na data desta revisao.
Nunca importar app.models aqui: revisao e fotografia, nao referencia viva.

Revision ID: 032
Revises: 031
"""
import sqlalchemy as sa
from alembic import op

revision = "032"
down_revision = "031"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # add_column direto (ALTER TABLE ADD COLUMN), sem batch: nao copia a tabela
    op.add_column("notifications", sa.Column("motivo", sa.String(), nullable=True))
    op.add_column("notifications", sa.Column("comentario", sa.Text(), nullable=True))
    op.add_column("notifications", sa.Column("comentado_em", sa.DateTime(), nullable=True))
    op.add_column("notifications", sa.Column("foto_status", sa.String(length=8), nullable=True))
    op.create_table(
        "silencios",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("listing_id", sa.String(), nullable=False),
        sa.Column("search_id", sa.Integer(), nullable=False),
        sa.Column("motivo", sa.String(), nullable=False),
        sa.Column("price_at", sa.Float(), nullable=True),
        sa.Column("score", sa.Integer(), nullable=True),
        sa.Column("criado_em", sa.DateTime(), nullable=False),
        sa.Column("atualizado_em", sa.DateTime(), nullable=False),
        sa.Column("comentario", sa.Text(), nullable=True),
        sa.Column("devia_avisar", sa.Boolean(), nullable=True),
        sa.Column("comentado_em", sa.DateTime(), nullable=True),
        sa.ForeignKeyConstraint(["listing_id"], ["listings.id"]),
        sa.ForeignKeyConstraint(["search_id"], ["searches.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_silencios_par", "silencios",
                    ["listing_id", "search_id"], unique=True)
    op.create_index("ix_silencios_search_id", "silencios", ["search_id"])
    op.create_index("ix_silencios_atualizado_em", "silencios",
                    ["atualizado_em"])


def downgrade() -> None:
    op.drop_table("silencios")
    with op.batch_alter_table("notifications") as batch:
        for c in ("foto_status", "comentado_em", "comentario", "motivo"):
            batch.drop_column(c)
