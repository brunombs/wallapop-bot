"""carimbo do juiz: notifications ganha juiz_no_envio

A confirmacao premium (T1.14) precisa registrar, por notificacao ENTREGUE, se
o juiz confirmou o anuncio ou se o alerta saiu fail-open (cota esgotada,
resposta malformada, ou o juiz nunca chegou a rodar). `juiz_no_envio` guarda
"premium" | "sem_juiz" | NULL (linhas anteriores a esta coluna). A fonte unica
da regra e `app.ai.confirm.juiz_no_envio`/`saiu_sem_juiz`: o carimbo aqui e o
aviso que o leitor ve na mensagem SEMPRE concordam.

`notifications.search_id` ja existe desde a 003 (associacao N:N das buscas);
esta revisao mexe SO na coluna nova.

DDL congelado, fotografia de app/models.py na data desta revisao.
Nunca importar app.models aqui: revisao e fotografia, nao referencia viva.

Revision ID: 005
Revises: 004
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "005"
down_revision = "004"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("notifications") as batch:
        batch.add_column(sa.Column("juiz_no_envio", sa.String(length=12),
                                   nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("notifications") as batch:
        batch.drop_column("juiz_no_envio")
