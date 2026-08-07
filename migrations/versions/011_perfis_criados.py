"""perfis_criados: custom_profiles e profile_overrides

T1.20 (geracao assistida de perfil pelos dois caminhos). Duas tabelas novas,
sem tocar em nenhuma existente:

`custom_profiles` e o perfil de produto criado pelo painel sem codigo
(`app/products/declarativo.montar`): a chave vira prefixo de toda chave de
produto dele, e o vocabulario (sinonimos, ruido, acompanha) e SOMADO ao do
perfil generico, nunca o substitui. Esta revisao so abre a tabela; a rota que
grava (`POST /profiles` em app/api/routes.py) e desta mesma tarefa.

`profile_overrides` guarda a diferenca que o painel sobrescreve num perfil DE
CODIGO (coluna nula = usa o valor do codigo). Nasce junto porque a OLX
(rotas_perfis.py) tem as duas tabelas na mesma leva; esta revisao so abre a
tabela, sem leitor nem escritor ainda (fica pronta para a tarefa que trouxer a
edicao completa do painel, sem exigir outra migracao).

JSONB da OLX vira Text aqui (coluna guarda JSON como string): este projeto ja
usa esse padrao em `listings.attrs` e `analyses.risk_flags`, e o SQLite nao tem
tipo JSON nativo.

DDL congelado, fotografia de app/models.py na data desta revisao.
Nunca importar app.models aqui: revisao e fotografia, nao referencia viva.

Revision ID: 011
Revises: 010
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "011"
down_revision = "010"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "custom_profiles",
        sa.Column("key", sa.String(length=12), nullable=False),
        sa.Column("display_name", sa.String(), nullable=False),
        sa.Column("display_name_plural", sa.String(), nullable=True),
        sa.Column("noun", sa.String(), nullable=True),
        sa.Column("prompt_rules", sa.Text(), nullable=True),
        sa.Column("sinonimos", sa.Text(), nullable=True),
        sa.Column("ruido", sa.Text(), nullable=True),
        sa.Column("acompanha", sa.Text(), nullable=True),
        sa.Column("ref_price_floor_eur", sa.Integer(), nullable=True),
        sa.Column("example_url", sa.Text(), nullable=True),
        sa.Column("ativo", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.Column("created_by", sa.String(), nullable=True),
        sa.PrimaryKeyConstraint("key"),
    )
    op.create_table(
        "profile_overrides",
        sa.Column("profile_key", sa.String(length=12), nullable=False),
        sa.Column("display_name", sa.String(), nullable=True),
        sa.Column("display_name_plural", sa.String(), nullable=True),
        sa.Column("example_url", sa.Text(), nullable=True),
        sa.Column("prompt_rules", sa.Text(), nullable=True),
        sa.Column("ref_price_floor_eur", sa.Integer(), nullable=True),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.Column("updated_by", sa.String(), nullable=True),
        sa.PrimaryKeyConstraint("profile_key"),
    )


def downgrade() -> None:
    op.drop_table("profile_overrides")
    op.drop_table("custom_profiles")
