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

LOTE = 2000


def upgrade() -> None:
    op.add_column("listings", sa.Column("lixo", sa.String(), nullable=True))
    # Existing listings: judge each one by its latest finished analysis, with
    # the same rules the gate uses.
    from app.lixo import motivo_do_anuncio

    conn = op.get_bind()
    ultimo = ""
    # Batches keep memory flat on large databases (the container has 512 MB).
    while True:
        linhas = conn.execute(
            sa.text(
                "SELECT l.id, l.title, l.description, a.profile_key, a.extracted "
                "FROM listings l JOIN analyses a ON a.id = ("
                "  SELECT MAX(id) FROM analyses WHERE listing_id = l.id AND status = 'done') "
                "WHERE l.id > :ultimo ORDER BY l.id LIMIT :lote"
            ),
            {"ultimo": ultimo, "lote": LOTE},
        ).all()
        if not linhas:
            break
        ultimo = linhas[-1][0]
        marcados = []
        for id_, titulo, descricao, perfil, extraido in linhas:
            motivo = motivo_do_anuncio(titulo, descricao, perfil, _defeitos(extraido))
            if motivo:
                marcados.append({"m": motivo, "i": id_})
        if marcados:
            conn.execute(sa.text("UPDATE listings SET lixo = :m WHERE id = :i"), marcados)


def _defeitos(extraido: str | None) -> list[str]:
    try:
        defeitos = json.loads(extraido or "{}").get("defects")
    except (ValueError, AttributeError):
        return []
    if not isinstance(defeitos, list):
        return []
    return [d for d in defeitos if isinstance(d, str)]


def downgrade() -> None:
    op.drop_column("listings", "lixo")
