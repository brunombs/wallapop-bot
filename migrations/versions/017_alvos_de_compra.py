"""searches ganha o alvo comercial: teto, margem e lista de variantes

A intencao comercial mora na BUSCA, e nao no perfil de produto: o perfil e
conhecimento sobre o produto (o que a Apple vendeu, o que o vendedor espanhol
escreve), enquanto teto e variantes desejadas sao do dono e mudam sem deploy.

O padrao de cada coluna E o comportamento de hoje, de proposito:

  teto_eur NULL          -> sem teto: so o score decide (o portao de hoje)
  margem_pct 25          -> so e lido quando ha teto
  variantes_permitidas "" -> qualquer variante passa (o portao de hoje)

E isso que permite migrar o banco de producao ANTES de recriar as buscas, sem
uma janela em que alguma busca ja criada passe a alertar diferente.

DDL congelado, fotografia de app/models.py na data desta revisao.
Nunca importar app.models aqui: revisao e fotografia, nao referencia viva.

Revision ID: 017
Revises: 016
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "017"
down_revision = "016"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("searches") as batch:
        batch.add_column(sa.Column("teto_eur", sa.Integer(), nullable=True))
        batch.add_column(sa.Column("margem_pct", sa.Integer(),
                                   nullable=False, server_default="25"))
        batch.add_column(sa.Column("variantes_permitidas", sa.Text(),
                                   nullable=False, server_default=""))


def downgrade() -> None:
    with op.batch_alter_table("searches") as batch:
        batch.drop_column("variantes_permitidas")
        batch.drop_column("margem_pct")
        batch.drop_column("teto_eur")
