"""Coluna ai_uso.segundos_max: a chamada mais demorada de cada grupo

Para decidir o tempo limite do juiz (90 s) e preciso o pior caso de quem
respondeu, nao so a media. As linhas que ja existem ficam com 0 (sem dado).

DDL congelado, fotografia de app/models.py na data desta revisao.
Nunca importar app.models aqui: revisao e fotografia, nao referencia viva.

Revision ID: 026
Revises: 025
"""
import sqlalchemy as sa
from alembic import op

revision = "026"
down_revision = "025"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("ai_uso") as batch:
        batch.add_column(sa.Column("segundos_max", sa.Float(), nullable=False,
                                   server_default="0"))


def downgrade() -> None:
    with op.batch_alter_table("ai_uso") as batch:
        batch.drop_column("segundos_max")
