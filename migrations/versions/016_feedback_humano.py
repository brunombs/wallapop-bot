"""analyses ganha feedback humano diagnostico com snapshots

O veredito do modo sombra fica na propria analise porque ele julga o score
daquela linha. `evaluation_score` e `evaluation_min_score` sao fotografias dos
numeros apresentados no instante da avaliacao: nao ha chave estrangeira nem
consulta viva que possa reescrever retroativamente a comparacao.

Todas as colunas sao anulaveis. NULL significa que a analise ainda nao foi
avaliada (ou, nos snapshots, que o score ainda nao existia).

DDL congelado, fotografia de app/models.py na data desta revisao.
Nunca importar app.models aqui: revisao e fotografia, nao referencia viva.

Revision ID: 016
Revises: 015
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "016"
down_revision = "015"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("analyses") as batch:
        batch.add_column(sa.Column("human_verdict", sa.String(length=4),
                                   nullable=True))
        batch.add_column(sa.Column("human_note", sa.Text(), nullable=True))
        batch.add_column(sa.Column("evaluated_at", sa.DateTime(), nullable=True))
        batch.add_column(sa.Column("evaluation_score", sa.Integer(),
                                   nullable=True))
        batch.add_column(sa.Column("evaluation_min_score", sa.Integer(),
                                   nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("analyses") as batch:
        batch.drop_column("evaluation_min_score")
        batch.drop_column("evaluation_score")
        batch.drop_column("evaluated_at")
        batch.drop_column("human_note")
        batch.drop_column("human_verdict")
