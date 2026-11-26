"""Coluna searches.origem_id: a busca de que esta e a versao local

DDL congelado, fotografia de app/models.py na data desta revisao.
Nunca importar app.models aqui: revisao e fotografia, nao referencia viva.

Revision ID: 028
Revises: 027
"""
import sqlalchemy as sa
from alembic import op

revision = "028"
down_revision = "027"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("searches") as batch:
        batch.add_column(sa.Column("origem_id", sa.Integer(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("searches") as batch:
        batch.drop_column("origem_id")
