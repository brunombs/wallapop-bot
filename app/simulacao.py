"""O portao de confianca: o que o bot TERIA alertado, sem mandar nada.

Passo 6 da secao "Operacao" da spec dos alvos de compra, e a trava contra
repetir os 296 alertas errados da busca `iphone 15 pro`. Le o banco, roda a
MESMA `app.ai.portao.explica_alvo` que o worker usa, e devolve linhas para
alguem ler. Nao escreve nada, nao enfileira nada, nao chama rede.

A regra NAO e reescrita aqui, de proposito. Uma versao em SQL deste filtro
seria a segunda copia da regua — o defeito que a spec inteira existe para
evitar — e ela erraria em silencio, aprovando no relatorio o que o bot depois
faria diferente.
"""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import select

from app.ai.portao import explica_alvo
from app.models import Analysis, Listing, ListingSearch, Notification, Search


@dataclass(frozen=True)
class LinhaSimulada:
    """Um par (anuncio, busca) e o veredito do portao sobre ele."""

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
    """Um alerta que JA SAIU, medido contra a configuracao nova."""

    listing_id: str
    title: str
    price: float | None
    variant_key: str | None
    score: int | None
    ainda_alertaria: bool
    busca_que_alertaria: str | None


def _ultima_analise(session, listing_id: str) -> Analysis | None:
    """A analise vigente do anuncio: a mais recente concluida.

    Mesmo criterio do `handle_price_drop` e do `notificar_vinculo_novo` — o
    simulador tem de olhar exatamente o que o worker olharia.
    """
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
    """Todo anuncio vinculado a esta busca, com o veredito do portao.

    Devolve TUDO, inclusive o que cala: e a lista dos que calam, agrupada por
    motivo, que mostra se a lista de variantes esta apertada demais.
    """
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
        alerta, motivo = explica_alvo(search, listing, analysis)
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
    """Todas as buscas ativas e nao arquivadas, uma entrada por busca."""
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
    """Quantos anuncios por motivo. E a leitura rapida do relatorio."""
    contagem: dict[str, int] = {}
    for linha in linhas:
        contagem[linha.motivo] = contagem.get(linha.motivo, 0) + 1
    return contagem


def revisar_historico(session) -> list[LinhaHistorico]:
    """Os alertas JA ENVIADOS, medidos contra a configuracao de hoje.

    E a comparacao que da sentido as 395 linhas de `notifications` preservadas
    no passo 2 da operacao: quantos dos alertas antigos a regra nova mataria.
    Por isso arquivar venceu deletar — o DELETE levaria junto a propria medicao
    que justifica a reforma.
    """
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
        casa = next((b for b in buscas if explica_alvo(b, listing, analysis)[0]), None)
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
