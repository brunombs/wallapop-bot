"""Permanently delete a search and everything that only exists because of it.

Removes the search family (the search and its local variants), their links,
alerts and silences, the listings no other search covers, and sellers left
without listings. Commented alerts and marked silences are first saved to a
JSON file next to the database; if that write fails, nothing is deleted.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

from sqlalchemy import delete, exists, or_, select
from sqlalchemy.orm import aliased

from app.db import devolver_paginas, utcnow
from app.models import (
    Analysis,
    Listing,
    ListingSearch,
    Notification,
    PricePoint,
    Search,
    Seller,
    Silencio,
)
from app.revisao import busca_dict, texto_limpo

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


def _alertas_comentados(session, familia: list[int]) -> list:
    return session.execute(
        select(Notification, Listing, Search)
        .outerjoin(Listing, Listing.id == Notification.listing_id)
        .outerjoin(Search, Search.id == Notification.search_id)
        .where(Notification.search_id.in_(familia), Notification.comentario.is_not(None))
        .order_by(Notification.id)
    ).all()


def _silencios_marcados(session, familia: list[int]) -> list:
    return session.execute(
        select(Silencio, Listing, Search)
        .join(Listing, Listing.id == Silencio.listing_id)
        .join(Search, Search.id == Silencio.search_id)
        .where(
            Silencio.search_id.in_(familia),
            or_(Silencio.comentario.is_not(None), Silencio.devia_avisar.is_not(None)),
        )
        .order_by(Silencio.id)
    ).all()


def _item_enviado(n: Notification, lst: Listing | None, srch: Search | None) -> dict:
    return _item(
        lst,
        srch,
        notification_id=n.id,
        preco_no_alerta=n.price_at,
        score=n.score,
        motivo=n.motivo,
        texto=texto_limpo(n.text),
        enviado_em=n.sent_at,
        comentario=n.comentario,
        comentado_em=n.comentado_em,
        tem_foto=n.foto_status == "ok",
    )


def _item_calado(x: Silencio, lst: Listing, srch: Search) -> dict:
    return _item(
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


def _gravar_arquivo(session, nome: str, dados: dict) -> str:
    """Write the JSON in the archive folder next to the database."""
    pasta = Path(session.get_bind().url.database).parent / "comentarios-arquivados"
    pasta.mkdir(parents=True, exist_ok=True)
    destino = pasta / nome
    destino.write_text(
        json.dumps(dados, ensure_ascii=False, indent=1, default=str), encoding="utf-8"
    )
    return str(destino)


def arquivar_comentarios(session, familia: list[int]) -> str | None:
    """Save the family's commented alerts and marked silences to JSON.

    Returns the file path, or None when there is nothing to save.
    """
    alertas = _alertas_comentados(session, familia)
    calados = _silencios_marcados(session, familia)
    if not alertas and not calados:
        return None
    agora = utcnow()
    buscas = session.execute(select(Search).where(Search.id.in_(familia))).scalars().all()
    dados = {
        "gerado_em": agora.isoformat(),
        "motivo": "busca apagada",
        "buscas": [busca_dict(b) for b in buscas],
        "enviados": [_item_enviado(n, lst, srch) for n, lst, srch in alertas],
        "calados_marcados": [_item_calado(x, lst, srch) for x, lst, srch in calados],
    }
    return _gravar_arquivo(session, f"busca-{familia[0]}-{agora:%Y%m%d-%H%M%S}.json", dados)


def _anuncios_exclusivos(session, familia: list[int]) -> list:
    """Listings no search outside the family covers, computed in SQL."""
    outro = aliased(ListingSearch)
    nao_fora = ~exists().where(
        outro.listing_id == ListingSearch.listing_id, outro.search_id.not_in(familia)
    )
    return list(
        session.execute(
            select(ListingSearch.listing_id)
            .where(ListingSearch.search_id.in_(familia), nao_fora)
            .distinct()
            .order_by(ListingSearch.listing_id)
        )
        .scalars()
        .all()
    )


def _vendedores_dos_anuncios(session, anuncios: list) -> list:
    vendedores = set()
    for lote in _em_lotes(anuncios):
        vendedores.update(
            session.execute(
                select(Listing.seller_id).where(
                    Listing.id.in_(lote), Listing.seller_id.is_not(None)
                )
            )
            .scalars()
            .all()
        )
    return sorted(vendedores)


def _apagar_dependentes(session, familia: list[int], exclusivos: list, r: Apagado) -> None:
    """Delete the rows that point at the family or at its exclusive listings."""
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
        r.analises += session.execute(
            delete(Analysis).where(Analysis.listing_id.in_(lote))
        ).rowcount
        r.precos += session.execute(
            delete(PricePoint).where(PricePoint.listing_id.in_(lote))
        ).rowcount


def _apagar_vendedores_orfaos(session, vendedores: list) -> int:
    """Delete the given sellers that have no listing left; returns how many."""
    sem_anuncio = set(vendedores)
    if not sem_anuncio:
        return 0
    # seller_id has no index, so read it once instead of scanning the table per batch.
    usados = session.scalars(
        select(Listing.seller_id)
        .where(Listing.seller_id.is_not(None))
        .execution_options(yield_per=5000)
    )
    try:
        for parte in usados.partitions():
            sem_anuncio.difference_update(parte)
            if not sem_anuncio:
                break
    finally:
        usados.close()
    apagados = 0
    for lote in _em_lotes(sorted(sem_anuncio)):
        apagados += session.execute(delete(Seller).where(Seller.id.in_(lote))).rowcount
    return apagados


def apagar_busca(session, search_id: int) -> Apagado | None:
    """Delete the search family and commit. Returns None if it does not exist."""
    if session.get(Search, search_id) is None:
        return None
    familia = ids_da_familia(session, search_id)
    r = Apagado(buscas=len(familia))
    r.arquivo = arquivar_comentarios(session, familia)

    exclusivos = _anuncios_exclusivos(session, familia)
    # Read before the listings go away.
    vendedores = _vendedores_dos_anuncios(session, exclusivos)
    _apagar_dependentes(session, familia, exclusivos, r)

    r.vinculos = session.execute(
        delete(ListingSearch).where(ListingSearch.search_id.in_(familia))
    ).rowcount
    for lote in _em_lotes(exclusivos):
        r.anuncios += session.execute(delete(Listing).where(Listing.id.in_(lote))).rowcount
    r.vendedores = _apagar_vendedores_orfaos(session, vendedores)

    session.execute(delete(Search).where(Search.id.in_(familia[1:])))
    session.execute(delete(Search).where(Search.id == search_id))
    session.commit()
    if exclusivos:
        devolver_paginas(session)
    return r
