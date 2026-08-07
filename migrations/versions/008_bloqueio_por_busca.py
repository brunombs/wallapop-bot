"""bloqueio_por_busca: searches ganha blocked_until, block_level,
full_sweep_cursor e total_remoto

T1.17 (operacao anti-ban). As quatro colunas sao por busca porque as tres
decisoes que elas carregam sao por busca:

- `blocked_until`/`block_level`: um 403 numa varredura pausa SO aquela busca,
  com escala de 300/900/3600 s. Antes, o worker guardava um cooldown global em
  memoria e uma busca azarada parava o bot inteiro; e, por ser memoria, um
  restart do container devolvia o ritmo cheio a um bot que o Wallapop acabara
  de barrar.
- `full_sweep_cursor`: a varredura completa interrompida (bloqueio, watchdog)
  retoma de onde parou em vez de recomecar. Guarda JSON com o cursor da API, a
  hora em que a varredura COMECOU e as paginas ja lidas.
- `total_remoto`: o `remaining_documents` que o cursor do `/search/section`
  declara, para a aba de status dizer quanto do catalogo a busca ja viu.

Coluna nova em banco POPULADO (regra do projeto desde a T0.1): as tres
anulaveis nascem nulas, que e o estado correto de "nunca bloqueada, sem
varredura pela metade, total desconhecido"; `block_level` e NOT NULL com
server_default "0" para que as linhas existentes tenham nivel zero e nao nulo,
que e o que `bloquear_busca` incrementa.

DDL congelado, fotografia de app/models.py na data desta revisao.
Nunca importar app.models aqui: revisao e fotografia, nao referencia viva.

Revision ID: 008
Revises: 007
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "008"
down_revision = "007"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("searches") as batch:
        batch.add_column(sa.Column("blocked_until", sa.DateTime(), nullable=True))
        batch.add_column(sa.Column("block_level", sa.Integer(), nullable=False,
                                   server_default="0"))
        batch.add_column(sa.Column("full_sweep_cursor", sa.Text(), nullable=True))
        batch.add_column(sa.Column("total_remoto", sa.Integer(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("searches") as batch:
        batch.drop_column("total_remoto")
        batch.drop_column("full_sweep_cursor")
        batch.drop_column("block_level")
        batch.drop_column("blocked_until")
