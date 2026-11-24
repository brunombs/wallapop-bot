"""A trava do vendedor suspeito passa a nascer LIGADA, e liga nas buscas de hoje

Combinado em 22/11/2026: calar o anuncio de conta suspeita e o padrao, e a
busca que quiser ver tudo desliga no painel. A 019 criou a coluna com padrao
FALSE ("ver a mao antes de decidir"); a mao foi vista.

Liga tambem nas buscas que ja existem: a decisao foi "ligado em toda busca", e
nenhuma busca de producao tinha sido desligada de proposito (todas estavam no
padrao). Downgrade volta so o padrao da coluna, porque nao ha como saber quem
estava ligado antes.

DDL congelado, fotografia de app/models.py na data desta revisao.
Nunca importar app.models aqui: revisao e fotografia, nao referencia viva.

Revision ID: 023
Revises: 022
"""
import sqlalchemy as sa
from alembic import op

revision = "023"
down_revision = "022"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("searches") as batch:
        batch.alter_column("bloquear_vendedor_suspeito",
                           existing_type=sa.Boolean(), existing_nullable=False,
                           server_default=sa.true())
    op.execute("UPDATE searches SET bloquear_vendedor_suspeito = 1")


def downgrade() -> None:
    with op.batch_alter_table("searches") as batch:
        batch.alter_column("bloquear_vendedor_suspeito",
                           existing_type=sa.Boolean(), existing_nullable=False,
                           server_default=sa.false())
