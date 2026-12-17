"""Index for sorting the listings page by price

Without it, sorting by price sorted the whole table before the LIMIT. The index
ends in the page's tie-breakers, so the page reads only its own rows.

Revision ID: 042
Revises: 041
"""

import sqlalchemy as sa
from alembic import op

revision = "042"
down_revision = "041"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_index(
        "ix_listings_ordem_preco",
        "listings",
        ["price", sa.text("first_seen_at DESC"), "id"],
    )


def downgrade() -> None:
    op.drop_index("ix_listings_ordem_preco", "listings")
