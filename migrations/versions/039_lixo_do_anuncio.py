"""Store why a listing is junk, so the listings page can hide it

Revision ID: 039
Revises: 038
"""
import json

import sqlalchemy as sa
from alembic import op

revision = "039"
down_revision = "038"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("listings", sa.Column("lixo", sa.String(), nullable=True))
    # Existing listings: judge each one by its latest finished analysis, with
    # the same rules the gate uses.
    from app.lixo import motivo_do_anuncio

    conn = op.get_bind()
    linhas = conn.execute(
        sa.text(
            "SELECT l.id, l.title, l.description, a.profile_key, a.extracted "
            "FROM listings l JOIN analyses a ON a.id = ("
            "  SELECT MAX(id) FROM analyses WHERE listing_id = l.id AND status = 'done')"
        )
    ).all()
    for id_, titulo, descricao, perfil, extraido in linhas:
        try:
            defeitos = json.loads(extraido or "{}").get("defects")
        except ValueError:
            defeitos = None
        if not isinstance(defeitos, list):
            defeitos = []
        defeitos = [d for d in defeitos if isinstance(d, str)]
        motivo = motivo_do_anuncio(titulo, descricao, perfil, defeitos)
        if motivo:
            conn.execute(
                sa.text("UPDATE listings SET lixo = :m WHERE id = :i"), {"m": motivo, "i": id_}
            )


def downgrade() -> None:
    op.drop_column("listings", "lixo")
