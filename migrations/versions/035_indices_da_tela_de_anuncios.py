"""Indices da tela de Anuncios: ordenar por data e a ultima analise concluida

A lista ordena por `first_seen_at` (sem indice lia a tabela inteira, ~580 MB com
`raw` e `detail_raw`) e pega, por anuncio, a nota da ultima analise `done`. Sem
ANALYZE (a producao nao roda), o SQLite escolhia `ix_analyses_status` para essa
subconsulta e levava segundos; `(listing_id, status, id)` resolve.

Revision ID: 035
Revises: 033
"""
from alembic import op

revision = "035"
down_revision = "033"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_index("ix_listings_first_seen", "listings", ["first_seen_at"])
    op.create_index("ix_analyses_listing_status_id", "analyses",
                    ["listing_id", "status", "id"])


def downgrade() -> None:
    op.drop_index("ix_analyses_listing_status_id", "analyses")
    op.drop_index("ix_listings_first_seen", "listings")
