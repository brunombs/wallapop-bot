"""notificacao_unica_por_par: indice unico (listing_id, search_id) em notifications

Porte de reaberturas.py da OLX (T1.16): a queda de preco realerta reutilizando
A MESMA linha de Notification por par (anuncio, busca), nunca duplicando. O
indice unico e a trava estrutural desse anti-spam, no banco, e nao so na
politica: sem ele, app.telegram.enqueue_alert poderia inserir uma segunda
linha para o mesmo par se algum caminho novo esquecesse de checar a
existente primeiro.

`search_id` ja vem preenchido de forma confiavel desde a associacao N:N
(migracao 003) para toda linha nova; so as linhas antigas (anteriores aquela
migracao) e os avisos de ops (sem busca) tem `search_id` nulo, e o SQLite
trata NULL como distinto em toda comparacao de indice unico, entao essas
linhas nunca colidem entre si nem com as demais.

DDL congelado, fotografia de app/models.py na data desta revisao.
Nunca importar app.models aqui: revisao e fotografia, nao referencia viva.

Revision ID: 007
Revises: 006
"""
from __future__ import annotations

from alembic import op

revision = "007"
down_revision = "006"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_index("ix_notifications_listing_search", "notifications",
                    ["listing_id", "search_id"], unique=True)


def downgrade() -> None:
    op.drop_index("ix_notifications_listing_search", table_name="notifications")
