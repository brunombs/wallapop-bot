"""Sort orders of the listings page without scanning the table

Sorting by score or discount ran a correlated subquery per listing before the
LIMIT, and sorting by price sorted the whole table. The latest finished
analysis is now mirrored on `listings` by triggers, and each order has an index
ending in its tie-breakers, so a page reads only its own rows.

Revision ID: 042
Revises: 041
"""

import sqlalchemy as sa
from alembic import op

revision = "042"
down_revision = "041"
branch_labels = None
depends_on = None

_ULTIMA = (
    "(SELECT {col} FROM analyses WHERE listing_id = {ref}.listing_id "
    "AND status = 'done' ORDER BY id DESC LIMIT 1)"
)
_QUANDO = {
    "trg_analyses_nota_ins": "AFTER INSERT ON analyses",
    "trg_analyses_nota_upd": "AFTER UPDATE OF status, score, discount_pct, listing_id ON analyses",
    "trg_analyses_nota_del": "AFTER DELETE ON analyses",
}


def _trigger(nome: str) -> str:
    ref = "OLD" if nome.endswith("del") else "NEW"
    nota = _ULTIMA.format(col="score", ref=ref)
    desconto = _ULTIMA.format(col="discount_pct", ref=ref)
    return (
        f"CREATE TRIGGER IF NOT EXISTS {nome} {_QUANDO[nome]} BEGIN "
        f"UPDATE listings SET nota_atual = {nota}, desconto_atual = {desconto} "
        f"WHERE id = {ref}.listing_id AND "
        f"(nota_atual IS NOT {nota} OR desconto_atual IS NOT {desconto}); END"
    )


def upgrade() -> None:
    op.add_column("listings", sa.Column("nota_atual", sa.Integer(), nullable=True))
    op.add_column("listings", sa.Column("desconto_atual", sa.Float(), nullable=True))
    # Triggers come after the backfill so it does not fire them per row.
    op.execute(
        "UPDATE listings SET "
        "nota_atual = (SELECT score FROM analyses WHERE listing_id = listings.id "
        "AND status = 'done' ORDER BY id DESC LIMIT 1), "
        "desconto_atual = (SELECT discount_pct FROM analyses WHERE listing_id = listings.id "
        "AND status = 'done' ORDER BY id DESC LIMIT 1)"
    )
    op.create_index(
        "ix_listings_ordem_preco",
        "listings",
        ["price", sa.text("first_seen_at DESC"), "id"],
    )
    op.create_index(
        "ix_listings_ordem_nota",
        "listings",
        [sa.text("nota_atual DESC"), sa.text("first_seen_at DESC"), "id"],
    )
    op.create_index(
        "ix_listings_ordem_desconto",
        "listings",
        [sa.text("desconto_atual DESC"), sa.text("first_seen_at DESC"), "id"],
    )
    for nome in _QUANDO:
        op.execute(_trigger(nome))


def downgrade() -> None:
    for nome in _QUANDO:
        op.execute(f"DROP TRIGGER IF EXISTS {nome}")
    op.drop_index("ix_listings_ordem_desconto", "listings")
    op.drop_index("ix_listings_ordem_nota", "listings")
    op.drop_index("ix_listings_ordem_preco", "listings")
    op.drop_column("listings", "desconto_atual")
    op.drop_column("listings", "nota_atual")
