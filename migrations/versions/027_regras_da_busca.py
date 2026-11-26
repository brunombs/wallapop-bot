"""Coluna searches.regras e fim do perfil veiculo no banco

O perfil `veiculo` virou codigo (`app/products/veiculo.py`) com a mesma chave:
a linha de `custom_profiles` seria ignorada e acusada na aba Status como chave
repetida, entao sai. `regras` guarda o conjunto de regras do dono por busca.

DDL congelado, fotografia de app/models.py na data desta revisao.
Nunca importar app.models aqui: revisao e fotografia, nao referencia viva.

Revision ID: 027
Revises: 026
"""
import sqlalchemy as sa
from alembic import op

revision = "027"
down_revision = "026"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("searches") as batch:
        batch.add_column(sa.Column("regras", sa.String(30), nullable=False,
                                   server_default=""))
    op.execute("DELETE FROM custom_profiles WHERE key = 'veiculo'")


def downgrade() -> None:
    # A linha apagada nao volta: o backup pre-migracao a guarda.
    with op.batch_alter_table("searches") as batch:
        batch.drop_column("regras")
