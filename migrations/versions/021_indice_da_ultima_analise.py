"""Indice da ultima analise de cada anuncio.

A regua de preco (`_ULTIMA_ANALISE`, app/ai/score.py) procura a ultima analise
de cada comparavel por `listing_id`. Sem indice nessa coluna o SQLite lia a
tabela inteira por comparavel: com 138 mil analises, 45 s por consulta, e o
watchdog matava o processo a cada ~11 min (VPS, 11/2026).

DDL congelado, fotografia de app/models.py na data desta revisao.
Nunca importar app.models aqui: revisao e fotografia, nao referencia viva.

Revision ID: 021
Revises: 020
"""
from alembic import op

revision = "021"
down_revision = "020"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_index("ix_analyses_listing_id", "analyses", ["listing_id", "id"])


def downgrade() -> None:
    op.drop_index("ix_analyses_listing_id", table_name="analyses")
