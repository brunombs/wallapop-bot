"""Tabela ai_uso: o que cada chamada de IA rendeu, por dia, modelo e motivo

Em 24/11/2026 o 3.8 Flash gastava as 20 requisicoes do dia sem entregar nenhum
julgamento, e nem o log nem o banco diziam por que. `provider_state` conta o
GASTO; esta tabela conta o RESULTADO ("ok", "timeout", "http_503", ...) e os
tokens. Tabela nova e vazia: o upgrade nao mexe em dado nenhum.

DDL congelado, fotografia de app/models.py na data desta revisao.
Nunca importar app.models aqui: revisao e fotografia, nao referencia viva.

Revision ID: 024
Revises: 023
"""
import sqlalchemy as sa
from alembic import op

revision = "024"
down_revision = "023"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "ai_uso",
        sa.Column("dia", sa.String(), nullable=False),
        sa.Column("modelo", sa.String(), nullable=False),
        sa.Column("cadeia", sa.String(), nullable=False),
        sa.Column("resultado", sa.String(), nullable=False),
        sa.Column("n", sa.Integer(), nullable=False),
        sa.Column("tokens_entrada", sa.Integer(), nullable=False),
        sa.Column("tokens_saida", sa.Integer(), nullable=False),
        sa.Column("tokens_pensamento", sa.Integer(), nullable=False),
        sa.Column("segundos", sa.Float(), nullable=False),
        sa.Column("ultimo_detalhe", sa.String(), nullable=True),
        sa.Column("ultimo_em", sa.DateTime(), nullable=True),
        sa.PrimaryKeyConstraint("dia", "modelo", "cadeia", "resultado"),
    )


def downgrade() -> None:
    op.drop_table("ai_uso")
