"""Drop unused legacy tables and columns

Revision ID: 041
Revises: 040
"""

import sqlalchemy as sa
from alembic import op

revision = "041"
down_revision = "040"
branch_labels = None
depends_on = None

_ANALYSES_LEGADO = (
    "human_verdict",
    "human_note",
    "evaluated_at",
    "evaluation_score",
    "evaluation_min_score",
    "deal_confirmed",
    "confirm_reason",
    "confirm_model",
    "confirmed_at",
    "confirm_count",
    "risk_flags",
)


def upgrade() -> None:
    op.execute("DROP TABLE IF EXISTS segunda_olhada")
    op.execute("DROP TABLE IF EXISTS custom_profiles")
    op.execute("DROP TABLE IF EXISTS profile_overrides")

    op.execute("DROP INDEX IF EXISTS ix_listings_model_key")
    op.drop_column("listings", "model_key")

    for col in _ANALYSES_LEGADO:
        op.drop_column("analyses", col)

    op.drop_column("notifications", "juiz_no_envio")


def downgrade() -> None:
    op.add_column("notifications", sa.Column("juiz_no_envio", sa.String(12), nullable=True))

    op.add_column(
        "analyses",
        sa.Column("risk_flags", sa.Text(), nullable=False, server_default="[]"),
    )
    op.add_column(
        "analyses",
        sa.Column("confirm_count", sa.Integer(), nullable=False, server_default="0"),
    )
    op.add_column("analyses", sa.Column("confirmed_at", sa.DateTime(), nullable=True))
    op.add_column("analyses", sa.Column("confirm_model", sa.String(), nullable=True))
    op.add_column("analyses", sa.Column("confirm_reason", sa.Text(), nullable=True))
    op.add_column("analyses", sa.Column("deal_confirmed", sa.Boolean(), nullable=True))
    op.add_column("analyses", sa.Column("evaluation_min_score", sa.Integer(), nullable=True))
    op.add_column("analyses", sa.Column("evaluation_score", sa.Integer(), nullable=True))
    op.add_column("analyses", sa.Column("evaluated_at", sa.DateTime(), nullable=True))
    op.add_column("analyses", sa.Column("human_note", sa.Text(), nullable=True))
    op.add_column("analyses", sa.Column("human_verdict", sa.String(4), nullable=True))

    op.add_column("listings", sa.Column("model_key", sa.String(), nullable=True))
    op.create_index("ix_listings_model_key", "listings", ["model_key"])

    op.create_table(
        "segunda_olhada",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("listing_id", sa.String(), sa.ForeignKey("listings.id"), nullable=False),
        sa.Column("analysis_id", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(8), nullable=False),
        sa.Column("tentativas", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("modelo", sa.String(), nullable=True),
        sa.Column("fotos", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("achados", sa.Text(), nullable=False, server_default="[]"),
        sa.Column("motivos", sa.String(), nullable=False, server_default=""),
        sa.Column("resumo", sa.Text(), nullable=False, server_default=""),
        sa.Column("versao", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("olhado_at", sa.DateTime(), nullable=False),
    )
    op.create_index("ix_segunda_olhada_analysis_id", "segunda_olhada", ["analysis_id"], unique=True)
    op.create_index("ix_segunda_olhada_listing_id", "segunda_olhada", ["listing_id"])

    op.create_table(
        "custom_profiles",
        sa.Column("key", sa.String(12), primary_key=True),
        sa.Column("display_name", sa.String(), nullable=False),
        sa.Column("display_name_plural", sa.String(), nullable=True),
        sa.Column("noun", sa.String(), nullable=True),
        sa.Column("prompt_rules", sa.Text(), nullable=True),
        sa.Column("sinonimos", sa.Text(), nullable=True),
        sa.Column("ruido", sa.Text(), nullable=True),
        sa.Column("acompanha", sa.Text(), nullable=True),
        sa.Column("ref_price_floor_eur", sa.Integer(), nullable=True),
        sa.Column("example_url", sa.Text(), nullable=True),
        sa.Column("ativo", sa.Boolean(), nullable=False, server_default="1"),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.Column("created_by", sa.String(), nullable=True),
    )

    op.create_table(
        "profile_overrides",
        sa.Column("profile_key", sa.String(12), primary_key=True),
        sa.Column("display_name", sa.String(), nullable=True),
        sa.Column("display_name_plural", sa.String(), nullable=True),
        sa.Column("example_url", sa.Text(), nullable=True),
        sa.Column("prompt_rules", sa.Text(), nullable=True),
        sa.Column("ref_price_floor_eur", sa.Integer(), nullable=True),
        sa.Column("prompt_blocks", sa.Text(), nullable=True),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.Column("updated_by", sa.String(), nullable=True),
    )
