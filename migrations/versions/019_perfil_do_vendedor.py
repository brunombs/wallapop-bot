"""Tabela `sellers` e a trava `searches.bloquear_vendedor_suspeito`.

Motivo, medido em 03/09/2026: varios alertas de PS5 vinham de conta criada
perto da data do anuncio e sem nenhuma venda concluida. O bot nunca olhou o
vendedor — `listings.seller_id` existia desde a 001, preenchido em 34.964 de
34.964 linhas, e nunca foi lido por ninguem.

`bloquear_vendedor_suspeito` nasce FALSE, que e o comportamento de hoje:
ninguem passa a ser calado por esta migracao. A suspeita vira carimbo na
mensagem, e a trava fica ali para o dono ligar por busca quando quiser.

DDL congelado, fotografia de app/models.py na data desta revisao.
Nunca importar app.models aqui: revisao e fotografia, nao referencia viva.

Revision ID: 019
Revises: 018
"""
import sqlalchemy as sa
from alembic import op

revision = "019"
down_revision = "018"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "sellers",
        sa.Column("id", sa.String(), nullable=False),
        # Nulos de proposito: NULL e "nao perguntei", 0 e "a API disse zero".
        sa.Column("registrado_em", sa.DateTime(), nullable=True),
        sa.Column("vendas", sa.Integer(), nullable=True),
        sa.Column("avaliacoes", sa.Integer(), nullable=True),
        sa.Column("denuncias", sa.Integer(), nullable=True),
        sa.Column("nota", sa.Float(), nullable=True),
        sa.Column("tipo", sa.String(), nullable=True),
        sa.Column("situacao", sa.String(), nullable=False),
        sa.Column("veredito", sa.String(), nullable=True),
        sa.Column("perfil_raw", sa.Text(), nullable=True),
        sa.Column("stats_raw", sa.Text(), nullable=True),
        sa.Column("visto_em", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_sellers_visto_em", "sellers", ["visto_em"])
    # Indice do veredito: a mediana filtra por ele a cada analise.
    op.create_index("ix_sellers_veredito", "sellers", ["veredito"])
    with op.batch_alter_table("searches") as batch:
        batch.add_column(sa.Column("bloquear_vendedor_suspeito", sa.Boolean(),
                                   nullable=False, server_default=sa.false()))


def downgrade() -> None:
    with op.batch_alter_table("searches") as batch:
        batch.drop_column("bloquear_vendedor_suspeito")
    op.drop_index("ix_sellers_veredito", table_name="sellers")
    op.drop_index("ix_sellers_visto_em", table_name="sellers")
    op.drop_table("sellers")
