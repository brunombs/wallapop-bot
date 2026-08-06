"""envio em tres estados: listings.shipping passa a aceitar NULL

Antes, shipping era um booleano obrigatorio e a ausencia do dado virava falso.
Agora NULL significa desconhecido. Esta revisao so afrouxa a coluna: os valores
ja gravados sao preservados como estao (nao ha reinterpretacao retroativa, o
dado antigo so se corrige na proxima varredura, que reavalia o envio).

DDL congelado, fotografia de app/models.py na data desta revisao.
Nunca importar app.models aqui: revisao e fotografia, nao referencia viva.

Revision ID: 002
Revises: 001
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "002"
down_revision = "001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # SQLite nao tem ALTER COLUMN: batch_alter_table recria a tabela copiando
    # as linhas, os indices e a chave estrangeira existentes.
    with op.batch_alter_table("listings") as batch:
        batch.alter_column("shipping", existing_type=sa.Boolean(), nullable=True)


def downgrade() -> None:
    # Voltar exige um valor para as linhas desconhecidas; falso e o unico que
    # a coluna nao nula admite, e era o que o codigo antigo gravaria.
    op.execute(sa.text("update listings set shipping = 0 where shipping is null"))
    with op.batch_alter_table("listings") as batch:
        batch.alter_column("shipping", existing_type=sa.Boolean(), nullable=False)
