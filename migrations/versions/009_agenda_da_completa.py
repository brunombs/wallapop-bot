"""agenda_da_completa: searches ganha full_sweep_done_at

A varredura completa passou a ter DOIS relogios porque eles medem coisas
diferentes, e um campo so nao consegue servir aos dois:

- `last_full_sweep_at` (ja existia) e o INICIO da varredura, e e prova de
  COBERTURA: o anuncio cujo vinculo foi visto depois desse instante ainda esta
  no ar, e e assim que `_coberto_por_busca_ativa` decide o `gone`. Carimbar o
  fim aqui marcaria como morto o anuncio que a propria busca acabou de ver, ja
  que o `last_seen_at` de todo item da varredura e anterior ao fim dela.
- `full_sweep_done_at` (esta revisao) e o FIM, e e AGENDA: uma volta completa
  por dia. Com a retomada parcial da varredura, uma varredura pode comecar as 23h40
  e terminar as 00h20; agendar pelo inicio faria `full_sweep_due` ver "ontem",
  dar a volta por vencida e disparar uma segunda completa no mesmo dia, no pior
  momento possivel para o orcamento anti-ban.

BACKFILL do inicio para o fim nas linhas existentes: sem ele, todo banco em
producao subiria com `full_sweep_done_at` nulo, `full_sweep_due` diria "nunca
varreu" para todas as buscas de uma vez e o primeiro ciclo depois do deploy
sairia com uma volta completa simultanea em cada busca, que e exatamente a
rajada que o resto desta tarefa existe para evitar. O inicio de ontem e uma
aproximacao boa do fim de ontem para efeito de agenda diaria.

DDL congelado, fotografia de app/models.py na data desta revisao.
Nunca importar app.models aqui: revisao e fotografia, nao referencia viva.

Revision ID: 009
Revises: 008
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "009"
down_revision = "008"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("searches") as batch:
        batch.add_column(sa.Column("full_sweep_done_at", sa.DateTime(),
                                   nullable=True))
    op.execute(sa.text("update searches set full_sweep_done_at = "
                       "last_full_sweep_at where last_full_sweep_at is not null"))


def downgrade() -> None:
    with op.batch_alter_table("searches") as batch:
        batch.drop_column("full_sweep_done_at")
