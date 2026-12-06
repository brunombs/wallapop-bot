"""Indice do historico de preco por anuncio.

`price_history.listing_id` e chave estrangeira para `listings`, mas nao tinha
indice. Com `foreign_keys=ON`, apagar um anuncio obriga o SQLite a conferir se
alguma linha do historico ainda aponta para ele, e sem indice isso e ler a
tabela inteira POR ANUNCIO. Medido numa copia do banco da VPS (06/12/2026,
237 mil linhas no historico): apagar 500 anuncios levava 11,8 s; com o indice,
0,08 s. Apagar a busca do PS5 (15,5 mil anuncios) travou o banco por ~4 min e
o painel devolveu 504; a retencao diaria pagava ~12 s de trava por lote.

DDL congelado, fotografia de app/models.py na data desta revisao.
Nunca importar app.models aqui: revisao e fotografia, nao referencia viva.

Revision ID: 031
Revises: 030
"""
from alembic import op

revision = "031"
down_revision = "030"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_index("ix_price_history_listing_id", "price_history",
                    ["listing_id"])


def downgrade() -> None:
    op.drop_index("ix_price_history_listing_id", table_name="price_history")
