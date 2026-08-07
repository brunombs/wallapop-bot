"""analyses v2: extracao em lote, derivacao deterministica e corroboracao

A tabela `analyses` e DERRUBADA e recriada, e o motivo esta escrito aqui porque
uma migracao destrutiva nao pode depender de memoria de conversa: o banco de
producao ainda esta vazio de analises (o bot nao rodou em servidor), e o
conteudo antigo (`score`, `summary` e `fair_price` inventados por um LLM sem
estatistica) nao tem como ser convertido em nada do desenho novo. Migrar coluna
a coluna produziria linhas com `is_product` nulo, `extracted` vazio e chave de
variante nenhuma, ou seja, exatamente o que a extracao nova produz do zero, so
que ocupando lugar na fila.

Se algum dia esta revisao alcancar um banco COM analises que importem, o
caminho certo nao e esta migracao: e apagar so as `pending` e deixar as `done`
serem re-extraidas pelo backlog.

`listings` ganha os payloads crus (`raw`, `detail_raw`, `detail_fetched_at`) e
`searches` ganha `profile_key`, a fonte do perfil de cada anuncio.

DDL congelado, fotografia de app/models.py na data desta revisao.
Nunca importar app.models aqui: revisao e fotografia, nao referencia viva.

Revision ID: 004
Revises: 003
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "004"
down_revision = "003"
branch_labels = None
depends_on = None


def _cria_analyses() -> None:
    op.create_table(
        "analyses",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("listing_id", sa.String(), nullable=False),
        sa.Column("trigger", sa.String(), nullable=False),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("last_provider", sa.String(), nullable=True),
        sa.Column("price_at", sa.Float(), nullable=True),
        sa.Column("profile_key", sa.String(length=12), nullable=True),
        sa.Column("is_product", sa.Boolean(), nullable=True),
        sa.Column("extracted", sa.Text(), nullable=False),
        sa.Column("variant_key", sa.String(length=80), nullable=True),
        sa.Column("fallback_key", sa.String(length=60), nullable=True),
        sa.Column("condition", sa.String(), nullable=True),
        sa.Column("confidence", sa.Float(), nullable=True),
        sa.Column("ref_price", sa.Float(), nullable=True),
        sa.Column("ref_count", sa.Integer(), nullable=True),
        sa.Column("ref_kind", sa.String(length=12), nullable=True),
        sa.Column("discount_pct", sa.Float(), nullable=True),
        sa.Column("score", sa.Integer(), nullable=True),
        sa.Column("score_version", sa.Integer(), nullable=True),
        sa.Column("deal_confirmed", sa.Boolean(), nullable=True),
        sa.Column("confirm_reason", sa.Text(), nullable=True),
        sa.Column("confirm_model", sa.String(), nullable=True),
        sa.Column("confirmed_at", sa.DateTime(), nullable=True),
        sa.Column("confirm_count", sa.Integer(), nullable=False),
        sa.Column("verdict", sa.Text(), nullable=False),
        sa.Column("risk_flags", sa.Text(), nullable=False),
        sa.Column("provider", sa.String(), nullable=True),
        sa.Column("error", sa.String(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("analyzed_at", sa.DateTime(), nullable=True),
        sa.Column("scored_at", sa.DateTime(), nullable=True),
        sa.ForeignKeyConstraint(["listing_id"], ["listings.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_analyses_status", "analyses", ["status"], unique=False)
    op.create_index("ix_analyses_variant_key", "analyses", ["variant_key"],
                    unique=False)
    op.create_index("ix_analyses_fallback_key", "analyses", ["fallback_key"],
                    unique=False)


def _cria_analyses_v1() -> None:
    """A tabela como a 003 a deixou, para o downgrade devolver o schema antigo."""
    op.create_table(
        "analyses",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("listing_id", sa.String(), nullable=False),
        sa.Column("profile_key", sa.String(), nullable=True),
        sa.Column("trigger", sa.String(), nullable=False),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("last_provider", sa.String(), nullable=True),
        sa.Column("price_at", sa.Float(), nullable=True),
        sa.Column("model_key", sa.String(), nullable=True),
        sa.Column("storage", sa.String(), nullable=True),
        sa.Column("condition", sa.String(), nullable=True),
        sa.Column("defects", sa.String(), nullable=False),
        sa.Column("red_flags", sa.String(), nullable=False),
        sa.Column("fair_price", sa.Float(), nullable=True),
        sa.Column("score", sa.Integer(), nullable=True),
        sa.Column("confirmed", sa.Boolean(), nullable=False),
        sa.Column("summary", sa.String(), nullable=False),
        sa.Column("provider", sa.String(), nullable=True),
        sa.Column("error", sa.String(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("analyzed_at", sa.DateTime(), nullable=True),
        sa.ForeignKeyConstraint(["listing_id"], ["listings.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_analyses_status", "analyses", ["status"], unique=False)


def upgrade() -> None:
    op.drop_index("ix_analyses_status", table_name="analyses")
    op.drop_table("analyses")
    _cria_analyses()
    with op.batch_alter_table("listings") as batch:
        batch.add_column(sa.Column("raw", sa.Text(), nullable=True))
        batch.add_column(sa.Column("detail_raw", sa.Text(), nullable=True))
        batch.add_column(sa.Column("detail_fetched_at", sa.DateTime(),
                                   nullable=True))
    # `generico` e o padrao do registro de perfis: a busca que ja existe passa a
    # analisar produto em geral, que e o unico palpite honesto sobre ela.
    with op.batch_alter_table("searches") as batch:
        batch.add_column(sa.Column("profile_key", sa.String(length=12),
                                   nullable=False, server_default="generico"))


def downgrade() -> None:
    with op.batch_alter_table("searches") as batch:
        batch.drop_column("profile_key")
    with op.batch_alter_table("listings") as batch:
        batch.drop_column("detail_fetched_at")
        batch.drop_column("detail_raw")
        batch.drop_column("raw")
    op.drop_index("ix_analyses_fallback_key", table_name="analyses")
    op.drop_index("ix_analyses_variant_key", table_name="analyses")
    op.drop_index("ix_analyses_status", table_name="analyses")
    op.drop_table("analyses")
    _cria_analyses_v1()
