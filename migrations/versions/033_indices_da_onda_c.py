"""Indices da Onda C: repontuacao, backfill de vendedor e poda de payload

Sem eles a repontuacao lia todas as analises concluidas a cada ~5 s e o
backfill e a poda liam `listings` inteira. Sem ANALYZE de proposito: medido
na copia da producao, ele nao melhorou nada e piorou uma consulta do Status.

Numerada 033 mas aplicada DEPOIS da 034 (as duas ondas andaram em paralelo).

Revision ID: 033
Revises: 034
"""
import sqlalchemy as sa
from alembic import op

revision = "033"
down_revision = "034"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_index("ix_analyses_repontuacao", "analyses",
                    ["status", "score_version", "score", "ref_kind",
                     "scored_at"])
    op.create_index("ix_listings_status_first_seen", "listings",
                    ["status", "first_seen_at"])
    op.create_index("ix_listings_raw_pendente", "listings", ["first_seen_at"],
                    sqlite_where=sa.text("raw IS NOT NULL"))
    op.create_index("ix_listings_detail_raw_pendente", "listings",
                    ["detail_fetched_at"],
                    sqlite_where=sa.text("detail_raw IS NOT NULL"))


def downgrade() -> None:
    op.drop_index("ix_listings_detail_raw_pendente", "listings")
    op.drop_index("ix_listings_raw_pendente", "listings")
    op.drop_index("ix_listings_status_first_seen", "listings")
    op.drop_index("ix_analyses_repontuacao", "analyses")
