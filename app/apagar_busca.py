"""Permanently delete a search and everything that only exists because of it.

Removes the search family (the search and its local variants), their links,
alerts and silences, the listings no other search covers, and sellers left
without listings. Commented alerts and marked silences are first saved to a
JSON file next to the database; if that write fails, nothing is deleted.
"""

from __future__ import annotations

import html
import json
import re
from dataclasses import dataclass
from pathlib import Path

from sqlalchemy import delete, or_, select

from app.db import utcnow
from app.models import (
    Analysis,
    Listing,
    ListingSearch,
    Notification,
    PricePoint,
    Search,
    SegundaOlhada,
    Seller,
    Silencio,
)

# SQLite caps the number of bound parameters per query.
_LOTE = 500


@dataclass
class Apagado:
    buscas: int = 0
    anuncios: int = 0
    vinculos: int = 0
    analises: int = 0
    avisos: int = 0
    precos: int = 0
    vendedores: int = 0
    silencios: int = 0
    arquivo: str | None = None


def ids_da_familia(session, search_id: int) -> list[int]:
    """The search and its local variants, parent first."""
    filhas = session.execute(select(Search.id).where(Search.origem_id == search_id)).scalars().all()
    return [search_id, *filhas]


def _em_lotes(ids: list):
    for i in range(0, len(ids), _LOTE):
        yield ids[i : i + _LOTE]


def _texto_limpo(texto: str | None) -> str:
    """Strip Telegram HTML from an alert text."""
    return html.unescape(re.sub(r"<[^>]+>", "", texto or ""))


def _item(listing: Listing | None, search: Search | None, **extra) -> dict:
    return {
        "search_id": search.id if search else None,
        "busca": search.name if search else None,
        "listing_id": listing.id if listing else None,
        "titulo": listing.title if listing else None,
        "descricao": listing.description if listing else None,
        "preco_atual": listing.price if listing else None,
        "status_do_anuncio": listing.status if listing else None,
        "web_url": listing.web_url if listing else None,
        **extra,
    }


def arquivar_comentarios(session, familia: list[int]) -> str | None:
    """Save the family's commented alerts and marked silences to JSON.

    Returns the file path, or None when there is nothing to save.
    """
    alertas = session.execute(
        select(Notification, Listing, Search)
        .outerjoin(Listing, Listing.id == Notification.listing_id)
        .outerjoin(Search, Search.id == Notification.search_id)
        .where(Notification.search_id.in_(familia), Notification.comentario.is_not(None))
        .order_by(Notification.id)
    ).all()
    calados = session.execute(
        select(Silencio, Listing, Search)
        .join(Listing, Listing.id == Silencio.listing_id)
        .join(Search, Search.id == Silencio.search_id)
        .where(
            Silencio.search_id.in_(familia),
            or_(Silencio.comentario.is_not(None), Silencio.devia_avisar.is_not(None)),
        )
        .order_by(Silencio.id)
    ).all()
    if not alertas and not calados:
        return None
    agora = utcnow()
    buscas = session.execute(select(Search).where(Search.id.in_(familia))).scalars().all()
    dados = {
        "gerado_em": agora.isoformat(),
        "motivo": "busca apagada",
        "buscas": [
            {
                "id": b.id,
                "nome": b.name,
                "perfil": b.profile_key,
                "teto_eur": b.teto_eur,
                "margem_pct": b.margem_pct,
                "min_score": b.min_score,
                "variantes_permitidas": b.variantes_permitidas,
                "regras": b.regras,
            }
            for b in buscas
        ],
        "enviados": [
            _item(
                lst,
                srch,
                notification_id=n.id,
                preco_no_alerta=n.price_at,
                score=n.score,
                motivo=n.motivo,
                texto=_texto_limpo(n.text),
                enviado_em=n.sent_at,
                comentario=n.comentario,
                comentado_em=n.comentado_em,
                tem_foto=n.foto_status == "ok",
            )
            for n, lst, srch in alertas
        ],
        "calados_marcados": [
            _item(
                lst,
                srch,
                silencio_id=x.id,
                preco_no_alerta=x.price_at,
                score=x.score,
                motivo=x.motivo,
                devia_avisar=x.devia_avisar,
                comentario=x.comentario,
                comentado_em=x.comentado_em,
            )
            for x, lst, srch in calados
        ],
    }
    pasta = Path(session.get_bind().url.database).parent / "comentarios-arquivados"
    pasta.mkdir(parents=True, exist_ok=True)
    destino = pasta / f"busca-{familia[0]}-{agora:%Y%m%d-%H%M%S}.json"
    destino.write_text(
        json.dumps(dados, ensure_ascii=False, indent=1, default=str), encoding="utf-8"
    )
    return str(destino)


def apagar_busca(session, search_id: int) -> Apagado | None:
    """Delete the search family and commit. Returns None if it does not exist."""
    if session.get(Search, search_id) is None:
        return None
    familia = ids_da_familia(session, search_id)
    r = Apagado(buscas=len(familia))
    r.arquivo = arquivar_comentarios(session, familia)

    # Listings no search outside the family covers.
    da_familia = set(
        session.execute(
            select(ListingSearch.listing_id).where(ListingSearch.search_id.in_(familia))
        )
        .scalars()
        .all()
    )
    de_fora = set(
        session.execute(
            select(ListingSearch.listing_id).where(ListingSearch.search_id.not_in(familia))
        )
        .scalars()
        .all()
    )
    exclusivos = sorted(da_familia - de_fora)

    vendedores = set()
    for lote in _em_lotes(exclusivos):
        vendedores.update(
            session.execute(
                select(Listing.seller_id).where(
                    Listing.id.in_(lote), Listing.seller_id.is_not(None)
                )
            )
            .scalars()
            .all()
        )

    # Alerts of removed listings may have a NULL or stale search_id.
    r.avisos += session.execute(
        delete(Notification).where(Notification.search_id.in_(familia))
    ).rowcount
    # Silences reference both listing and search, so they go first.
    r.silencios += session.execute(delete(Silencio).where(Silencio.search_id.in_(familia))).rowcount
    for lote in _em_lotes(exclusivos):
        r.avisos += session.execute(
            delete(Notification).where(Notification.listing_id.in_(lote))
        ).rowcount
        r.silencios += session.execute(
            delete(Silencio).where(Silencio.listing_id.in_(lote))
        ).rowcount
        session.execute(delete(SegundaOlhada).where(SegundaOlhada.listing_id.in_(lote)))
        r.analises += session.execute(
            delete(Analysis).where(Analysis.listing_id.in_(lote))
        ).rowcount
        r.precos += session.execute(
            delete(PricePoint).where(PricePoint.listing_id.in_(lote))
        ).rowcount

    r.vinculos = session.execute(
        delete(ListingSearch).where(ListingSearch.search_id.in_(familia))
    ).rowcount
    for lote in _em_lotes(exclusivos):
        r.anuncios += session.execute(delete(Listing).where(Listing.id.in_(lote))).rowcount

    orfaos = []
    for lote in _em_lotes(sorted(vendedores)):
        ainda_usados = set(
            session.execute(select(Listing.seller_id).where(Listing.seller_id.in_(lote)))
            .scalars()
            .all()
        )
        orfaos.extend(v for v in lote if v not in ainda_usados)
    for lote in _em_lotes(orfaos):
        r.vendedores += session.execute(delete(Seller).where(Seller.id.in_(lote))).rowcount

    session.execute(delete(Search).where(Search.id.in_(familia[1:])))
    session.execute(delete(Search).where(Search.id == search_id))
    session.commit()
    return r
