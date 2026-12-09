"""ai_uso: tokens em cache e anuncios por chamada

Onda D (12/2026). Sem isto nao ha como saber se o cache implicito do Google
acerta nem quanto cada perfil gasta por anuncio (o perfil vai em `cadeia`).

DDL congelado, fotografia de app/models.py na data desta revisao.
Nunca importar app.models aqui: revisao e fotografia, nao referencia viva.

Revision ID: 034
Revises: 032
"""
import sqlalchemy as sa
from alembic import op

revision = "034"
down_revision = "032"
branch_labels = None
depends_on = None

_COLUNAS = ("tokens_cache", "anuncios")


def upgrade() -> None:
    # add_column direto (ALTER TABLE ADD COLUMN), sem batch: nao copia a tabela
    for coluna in _COLUNAS:
        op.add_column("ai_uso", sa.Column(coluna, sa.Integer(), nullable=False,
                                          server_default="0"))


def downgrade() -> None:
    with op.batch_alter_table("ai_uso") as batch:
        for coluna in reversed(_COLUNAS):
            batch.drop_column(coluna)
