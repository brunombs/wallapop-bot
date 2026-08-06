"""listing_searches: o anuncio vira global e a associacao com a busca sai da coluna

Antes, listings.search_id prendia o anuncio a busca que o capturou primeiro:
o mesmo anuncio visto por duas buscas so alertava em uma delas. Agora o
anuncio e global e o par (anuncio, busca) vive em listing_searches, com o
first_seen_at e o last_seen_at daquele par. analyses ganha profile_key (o
perfil da primeira busca que viu o anuncio) e notifications ganha search_id
(nulo nas linhas antigas, que nao tem busca atribuida).

DDL congelado, fotografia de app/models.py na data desta revisao.
Nunca importar app.models aqui: revisao e fotografia, nao referencia viva.

Revision ID: 003
Revises: 002
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "003"
down_revision = "002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "listing_searches",
        sa.Column("listing_id", sa.String(), nullable=False),
        sa.Column("search_id", sa.Integer(), nullable=False),
        sa.Column("first_seen_at", sa.DateTime(), nullable=False),
        sa.Column("last_seen_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["listing_id"], ["listings.id"]),
        sa.ForeignKeyConstraint(["search_id"], ["searches.id"]),
        sa.PrimaryKeyConstraint("listing_id", "search_id"),
    )
    op.create_index("ix_listing_searches_search", "listing_searches",
                    ["search_id"], unique=False)
    # Backfill antes de qualquer coisa tocar em listings: cada anuncio ja
    # gravado nasce vinculado a busca que o capturou, com as datas dele.
    op.execute(sa.text(
        "insert into listing_searches "
        "(listing_id, search_id, first_seen_at, last_seen_at) "
        "select id, search_id, first_seen_at, last_seen_at from listings"))
    # O indice composto morre antes do batch: ele cita search_id, e o batch
    # recria os indices da tabela depois de copiar as linhas.
    op.drop_index("ix_listings_search_status", table_name="listings")
    with op.batch_alter_table("listings") as batch:
        batch.drop_column("search_id")
    op.create_index("ix_listings_status", "listings", ["status"], unique=False)
    op.add_column("analyses", sa.Column("profile_key", sa.String(), nullable=True))
    with op.batch_alter_table("notifications") as batch:
        batch.add_column(sa.Column("search_id", sa.Integer(), nullable=True))
        batch.create_foreign_key("fk_notifications_search_id", "searches",
                                 ["search_id"], ["id"])


def downgrade() -> None:
    with op.batch_alter_table("notifications") as batch:
        batch.drop_constraint("fk_notifications_search_id", type_="foreignkey")
        batch.drop_column("search_id")
    with op.batch_alter_table("analyses") as batch:
        batch.drop_column("profile_key")
    op.drop_index("ix_listings_status", table_name="listings")
    # Voltar exige uma busca por anuncio: fica a mais antiga do par (a que o
    # capturou primeiro), e o anuncio sem vinculo nenhum vai embora, porque a
    # coluna e obrigatoria no schema antigo.
    with op.batch_alter_table("listings") as batch:
        batch.add_column(sa.Column("search_id", sa.Integer(), nullable=True))
        batch.create_foreign_key("fk_listings_search_id", "searches",
                                 ["search_id"], ["id"])
    op.execute(sa.text(
        "update listings set search_id = ("
        "select ls.search_id from listing_searches ls "
        "where ls.listing_id = listings.id "
        "order by ls.first_seen_at, ls.search_id limit 1)"))
    for filha in ("notifications", "analyses", "price_history"):
        op.execute(sa.text(
            f"delete from {filha} where listing_id in "
            "(select id from listings where search_id is null)"))
    op.execute(sa.text("delete from listings where search_id is null"))
    with op.batch_alter_table("listings") as batch:
        batch.alter_column("search_id", existing_type=sa.Integer(),
                           nullable=False)
    op.create_index("ix_listings_search_status", "listings",
                    ["search_id", "status"], unique=False)
    op.drop_index("ix_listing_searches_search", table_name="listing_searches")
    op.drop_table("listing_searches")
