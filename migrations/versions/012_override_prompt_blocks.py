"""profile_overrides ganha prompt_blocks

T1.21 (aba de perfis: saude + overrides editaveis). `ProductProfile.prompt_blocks`
existe desde sempre (app/products/base.py), mas nenhum perfil de codigo o usa
ainda; esta coluna e o que deixa o painel acrescentar blocos condicionais
(gatilho de titulo -> texto) a um perfil de codigo sem editar app/products/*.py.

JSON como TEXT (lista de {"gatilho","texto"}), mesmo padrao das colunas
sinonimos/ruido/acompanha de custom_profiles (011). `app/products/overrides.py`
compila cada bloco ao aplicar o registro efetivo; gatilho que nao compila (ou
bloco mal formado) e IGNORADO com o erro guardado para o painel mostrar, e nao
derruba o perfil inteiro.

DDL congelado, fotografia de app/models.py na data desta revisao.
Nunca importar app.models aqui: revisao e fotografia, nao referencia viva.

Revision ID: 012
Revises: 011
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "012"
down_revision = "011"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("profile_overrides") as batch:
        batch.add_column(sa.Column("prompt_blocks", sa.Text(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("profile_overrides") as batch:
        batch.drop_column("prompt_blocks")
