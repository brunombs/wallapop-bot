"""origem_baseline: memoriza se o vinculo nasceu no acervo inicial

Revision ID: 015
Revises: 014
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "015"
down_revision = "014"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("listing_searches") as batch:
        batch.add_column(sa.Column(
            "discovered_in_baseline", sa.Boolean(), nullable=False,
            server_default=sa.false(),
        ))
    # O schema antigo nao guardava a origem. Para análises sensor criadas após
    # o upgrade, tratar o legado como acervo é a escolha segura: impede alertas
    # retroativos sem alterar análises antigas, que têm outros gatilhos.
    op.execute(sa.text(
        "update listing_searches set discovered_in_baseline = 1"
    ))


def downgrade() -> None:
    with op.batch_alter_table("listing_searches") as batch:
        batch.drop_column("discovered_in_baseline")
