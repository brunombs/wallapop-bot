"""Coluna segunda_olhada.versao: qual pergunta gerou a resposta

DDL congelado, fotografia de app/models.py na data desta revisao.
Nunca importar app.models aqui: revisao e fotografia, nao referencia viva.

Revision ID: 030
Revises: 029
"""
import sqlalchemy as sa
from alembic import op

revision = "030"
down_revision = "029"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("segunda_olhada") as batch:
        batch.add_column(sa.Column("versao", sa.Integer(), nullable=False,
                                   server_default=sa.text("1")))


def downgrade() -> None:
    with op.batch_alter_table("segunda_olhada") as batch:
        batch.drop_column("versao")
