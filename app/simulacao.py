"""Dry run: what the bot would have alerted, without sending anything.

Reuses `app.ai.portao.explica_alvo` so the report cannot drift from the
worker's rule.
"""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import select

from app.ai.portao import explica_alvo
from app.centro import centro_efetivo
from app.models import Analysis, Listing, ListingSearch, Notification, Search


@dataclass(frozen=True)
class LinhaSimulada:
    """The gate's verdict on one (listing, search) pair."""

    search_id: int
    search_name: str
    listing_id: str
    title: str
    price: float | None
    variant_key: str | None
    fallback_key: str | None
    score: int | None
    alerta: bool
    motivo: str


@dataclass(frozen=True)
class LinhaHistorico:
    """A sent alert checked against the current settings."""

    listing_id: str
    title: str
    price: float | None
    variant_key: str | None
    score: int | None
    ainda_alertaria: bool
    busca_que_alertaria: str | None


def _ultima_analise(session, listing_id: str) -> Analysis | None:
    """Latest finished analysis, the same one the worker would use."""
    return (
        session.execute(
            select(Analysis)
            .where(Analysis.listing_id == listing_id, Analysis.status == "done")
            .order_by(Analysis.id.desc())
            .limit(1)
        )
        .scalars()
        .first()
    )


def simular_busca(session, search: Search) -> list[LinhaSimulada]:
    """Verdict for every listing of the search, including silenced ones."""
    linhas: list[LinhaSimulada] = []
    ids = (
        session.execute(
            select(ListingSearch.listing_id).where(ListingSearch.search_id == search.id)
        )
        .scalars()
        .all()
    )
    for listing_id in ids:
        listing = session.get(Listing, listing_id)
        analysis = _ultima_analise(session, listing_id)
        if listing is None or analysis is None:
            continue
        alerta, motivo = explica_alvo(search, listing, analysis, centro_efetivo(session, search))
        linhas.append(
            LinhaSimulada(
                search_id=search.id,
                search_name=search.name,
                listing_id=listing.id,
                title=listing.title,
                price=listing.price,
                variant_key=analysis.variant_key,
                fallback_key=analysis.fallback_key,
                score=analysis.score,
                alerta=alerta,
                motivo=motivo,
            )
        )
    linhas.sort(key=lambda linha: (not linha.alerta, linha.price or 0.0))
    return linhas


def simular(session) -> dict[int, list[LinhaSimulada]]:
    """Simulate every active, non-archived search."""
    buscas = (
        session.execute(
            select(Search)
            .where(Search.active.is_(True), Search.archived.is_(False))
            .order_by(Search.created_at, Search.id)
        )
        .scalars()
        .all()
    )
    return {b.id: simular_busca(session, b) for b in buscas}


def resumo(linhas: list[LinhaSimulada]) -> dict[str, int]:
    """Listing count per reason."""
    contagem: dict[str, int] = {}
    for linha in linhas:
        contagem[linha.motivo] = contagem.get(linha.motivo, 0) + 1
    return contagem


def revisar_historico(session) -> list[LinhaHistorico]:
    """Check which sent alerts would still alert today."""
    buscas = (
        session.execute(select(Search).where(Search.active.is_(True), Search.archived.is_(False)))
        .scalars()
        .all()
    )
    enviadas = (
        session.execute(
            select(Notification).where(Notification.status == "sent").order_by(Notification.id)
        )
        .scalars()
        .all()
    )
    linhas: list[LinhaHistorico] = []
    for notif in enviadas:
        listing = session.get(Listing, notif.listing_id)
        analysis = _ultima_analise(session, notif.listing_id)
        if listing is None or analysis is None:
            continue
        casa = next(
            (
                b
                for b in buscas
                if explica_alvo(b, listing, analysis, centro_efetivo(session, b))[0]
            ),
            None,
        )
        linhas.append(
            LinhaHistorico(
                listing_id=listing.id,
                title=listing.title,
                price=listing.price,
                variant_key=analysis.variant_key,
                score=analysis.score,
                ainda_alertaria=casa is not None,
                busca_que_alertaria=casa.name if casa is not None else None,
            )
        )
    return linhas
