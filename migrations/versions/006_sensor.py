"""sensor: searches ganha notify_enabled e notify_backlog

Porte do ADR 0006 do scrapper-olx-ai: duas colunas independentes em `searches`.
`notify_enabled=False` marca a busca como SENSOR (varre, persiste e repontua
normalmente, nunca enfileira Notification). `notify_backlog=False` silencia
so o acervo encontrado antes da busca terminar o proprio baseline; depois
disso (`baseline_done=True`) tudo que nasce alerta normalmente, com ou sem
`notify_backlog`. O gate mora so em app.ai.analyze.should_notify.

DDL congelado, fotografia de app/models.py na data desta revisao.
Nunca importar app.models aqui: revisao e fotografia, nao referencia viva.

Revision ID: 006
Revises: 005
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "006"
down_revision = "005"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("searches") as batch:
        batch.add_column(sa.Column("notify_enabled", sa.Boolean(),
                                   nullable=False, server_default="true"))
        batch.add_column(sa.Column("notify_backlog", sa.Boolean(),
                                   nullable=False, server_default="false"))


def downgrade() -> None:
    with op.batch_alter_table("searches") as batch:
        batch.drop_column("notify_backlog")
        batch.drop_column("notify_enabled")
