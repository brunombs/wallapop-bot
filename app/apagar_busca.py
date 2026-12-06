"""Apagar uma busca DE VEZ, com tudo o que so existe por causa dela.

Arquivar (`/searches/{id}/archive`) esconde a busca e guarda o historico.
Apagar e para quando o dono desistiu do produto e quer o banco limpo.

O que sai:
- a busca e as versoes locais dela (`Search.origem_id`), que sao a mesma
  familia e nao tem sentido sem a mae;
- os vinculos anuncio-busca (`listing_searches`) e os avisos delas;
- os anuncios que NENHUMA outra busca cobre, com historico de preco,
  analises, avisos e segunda olhada;
- os vendedores que so apareciam nesses anuncios (cache do vendedor).

O que fica: anuncio que outra busca tambem cobre (ele e global; so perde o
vinculo com a busca apagada) e vendedor que ainda tem anuncio no banco.

Tudo numa transacao so: ou sai tudo, ou nada.
"""
from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import delete, select

from app.models import (
    Analysis,
    Listing,
    ListingSearch,
    Notification,
    PricePoint,
    Search,
    SegundaOlhada,
    Seller,
)

# SQLite limita o numero de parametros por consulta; lotes evitam o teto.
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


def ids_da_familia(session, search_id: int) -> list[int]:
    """A busca e as versoes locais dela (mae primeiro)."""
    filhas = session.execute(
        select(Search.id).where(Search.origem_id == search_id)).scalars().all()
    return [search_id, *filhas]


def _em_lotes(ids: list):
    for i in range(0, len(ids), _LOTE):
        yield ids[i:i + _LOTE]


def apagar_busca(session, search_id: int) -> Apagado | None:
    """Apaga a busca e o que e so dela. Devolve as contagens, ou None se
    a busca nao existe. Faz o commit."""
    if session.get(Search, search_id) is None:
        return None
    familia = ids_da_familia(session, search_id)
    r = Apagado(buscas=len(familia))

    # Anuncios da familia que nenhuma busca de FORA cobre.
    da_familia = set(session.execute(
        select(ListingSearch.listing_id)
        .where(ListingSearch.search_id.in_(familia))).scalars().all())
    de_fora = set(session.execute(
        select(ListingSearch.listing_id)
        .where(ListingSearch.search_id.not_in(familia))).scalars().all())
    exclusivos = sorted(da_familia - de_fora)

    vendedores = set()
    for lote in _em_lotes(exclusivos):
        vendedores.update(session.execute(
            select(Listing.seller_id).where(Listing.id.in_(lote),
                                            Listing.seller_id.is_not(None))
        ).scalars().all())

    # Avisos: os da familia (mesmo de anuncio que fica) e os dos anuncios
    # que saem (podem ter search_id NULL ou de busca ja apagada).
    r.avisos += session.execute(delete(Notification).where(
        Notification.search_id.in_(familia))).rowcount
    for lote in _em_lotes(exclusivos):
        r.avisos += session.execute(delete(Notification).where(
            Notification.listing_id.in_(lote))).rowcount
        session.execute(delete(SegundaOlhada).where(
            SegundaOlhada.listing_id.in_(lote)))
        r.analises += session.execute(delete(Analysis).where(
            Analysis.listing_id.in_(lote))).rowcount
        r.precos += session.execute(delete(PricePoint).where(
            PricePoint.listing_id.in_(lote))).rowcount

    r.vinculos = session.execute(delete(ListingSearch).where(
        ListingSearch.search_id.in_(familia))).rowcount
    for lote in _em_lotes(exclusivos):
        r.anuncios += session.execute(delete(Listing).where(
            Listing.id.in_(lote))).rowcount

    # Vendedor so sai se nao sobrou anuncio nenhum dele no banco.
    orfaos = []
    for lote in _em_lotes(sorted(vendedores)):
        ainda_usados = set(session.execute(
            select(Listing.seller_id).where(Listing.seller_id.in_(lote))
        ).scalars().all())
        orfaos.extend(v for v in lote if v not in ainda_usados)
    for lote in _em_lotes(orfaos):
        r.vendedores += session.execute(delete(Seller).where(
            Seller.id.in_(lote))).rowcount

    # Filhas antes da mae (nao ha FK em origem_id, mas a ordem e a natural).
    session.execute(delete(Search).where(Search.id.in_(familia[1:])))
    session.execute(delete(Search).where(Search.id == search_id))
    session.commit()
    return r
