"""Orquestrador da fila de IA: escolhe quem entra no lote e o que sai dele.

A extracao propriamente dita mora em `app/ai/extract.py`; aqui fica so a
politica: quem esta pronto para ser analisado, em que ordem, em lotes de que
tamanho, e o que acontece com o resultado (nota, portao premium, notificacao
por busca vinculada).
"""
from __future__ import annotations

import logging
from datetime import timedelta

from sqlalchemy import or_, select

from app.ai.confirm import confirm_batch
from app.ai.extract import extract_batch
from app.ai.providers import AllProvidersExhausted
from app.ai.score import score_analysis
from app.config import Config
from app.db import utcnow
from app.models import Analysis, Listing, ListingSearch, Notification, Search

logger = logging.getLogger(__name__)

# Quanto o anuncio espera pelo detalhe antes de ser analisado sem ele. O
# detalhe (descricao completa e atributos) melhora muito a extracao, mas o
# orcamento anti-ban e finito e num pico de anuncios novos ele nao alcanca
# todos no mesmo ciclo. Sem este limite, o anuncio que ficou de fora do
# orcamento esperaria para sempre, calado: analisar so com titulo e preco e
# pior que analisar com detalhe, e MUITO melhor que nunca analisar.
ESPERA_POR_DETALHE_MIN = 15

# Volta atual do revezamento entre perfis, para deslocar quem comeca. So importa
# quando o limite e menor que o numero de perfis (orcamento quase esgotado): sem
# o deslocamento, a ordem alfabetica entregaria todas as sobras ao mesmo perfil
# para sempre.
_volta = 0


def _do_perfil(base, chave: str | None):
    """`base` restrito a um perfil. NULL nao casa com `==`, entao tem ramo."""
    if chave is None:
        return base.where(Analysis.profile_key.is_(None))
    return base.where(Analysis.profile_key == chave)


def perfis_com_fila(session, base) -> list[str | None]:
    """Os perfis que TEM trabalho nesta fila.

    Publico porque quem dimensiona o lote precisa do mesmo numero que o
    repartidor usa para calcular a cota: enquanto os dois contam por conta
    propria, o limite e a divisao podem divergir, e a divergencia aparece como
    lote menor do que o provedor aceita. Silencio puro, porque o lote pequeno
    funciona, so custa N vezes mais caro (a cota e por REQUISICAO).
    """
    coluna = base.with_only_columns(Analysis.profile_key).order_by(None)
    return list(session.execute(coluna.distinct()).scalars().all())


def fila_por_perfil(session, base, ordenacao, limite: int) -> list[Analysis]:
    """Ate `limite` analises de `base`, repartidas entre os perfis que tem fila.

    A fila era por data e nada mais, o que era justo por acidente enquanto havia
    um perfil so. Deixa de ser no momento em que uma busca e muito maior que as
    outras: ordenados por data, os milhares de anuncios de uma busca larga ficam
    na frente e o perfil pequeno nao recebe requisicao nenhuma nesse periodo.

    A regra e simples: divide o limite do ciclo entre os perfis que TEM
    trabalho, e o que um nao usa o outro aproveita. Ninguem fica parado, e
    ninguem monopoliza.
    """
    global _volta
    if limite <= 0:
        return []

    perfis = perfis_com_fila(session, base)
    if len(perfis) <= 1:
        return list(session.execute(
            base.order_by(*ordenacao).limit(limite)).scalars().all())

    _volta += 1
    ordem = sorted(perfis, key=lambda k: (k is None, k or ""))
    desloc = _volta % len(ordem)
    ordem = ordem[desloc:] + ordem[:desloc]

    # Divisao inteira arredonda para baixo de proposito: e melhor sobrar para a
    # segunda passada (que distribui por demanda real) do que estourar o teto.
    cota = max(1, limite // len(ordem))
    escolhidas: list[Analysis] = []
    vistas: set[int] = set()
    for chave in ordem:
        for analysis in session.execute(
                _do_perfil(base, chave).order_by(*ordenacao)
                .limit(cota)).scalars():
            escolhidas.append(analysis)
            vistas.add(analysis.id)

    # Segunda passada: a cota que um perfil nao tinha como usar vira trabalho de
    # quem tem fila. Sem ela, o revezamento deixaria requisicao parada com
    # anuncio esperando, que e o oposto do que ele existe para fazer.
    sobra = limite - len(escolhidas)
    if sobra > 0:
        escolhidas.extend(session.execute(
            base.where(Analysis.id.not_in(vistas))
            .order_by(*ordenacao).limit(sobra)).scalars())

    # `cota` arredonda para CIMA quando o limite e menor que o numero de perfis
    # (o `max(1, ...)`), entao a soma pode passar do teto. O corte aqui e o que
    # mantem o orcamento sendo um teto de verdade.
    return escolhidas[:limite]


def _fila_pendente():
    """As analises que estao prontas para entrar num lote.

    "Pronta" e ter o detalhe do anuncio OU ja ter esperado por ele demais (ver
    `ESPERA_POR_DETALHE_MIN`).
    """
    limite_de_espera = utcnow() - timedelta(minutes=ESPERA_POR_DETALHE_MIN)
    return (select(Analysis)
            .join(Listing, Listing.id == Analysis.listing_id)
            .where(Analysis.status == "pending",
                   Listing.discarded.is_(False), Listing.status != "gone",
                   or_(Listing.detail_fetched.is_(True),
                       Analysis.created_at <= limite_de_espera)))


def buscas_vinculadas(session, listing_id: str) -> list[Search]:
    """Buscas vivas que cobrem o anuncio, na ordem em que foram criadas."""
    return list(session.execute(
        select(Search).join(ListingSearch, ListingSearch.search_id == Search.id)
        .where(ListingSearch.listing_id == listing_id,
               Search.active.is_(True), Search.archived.is_(False))
        .order_by(Search.created_at, Search.id)).scalars().all())


def should_notify(session, listing: Listing, search: Search, score: int) -> bool:
    """Decisao por par (anuncio, busca): cada busca tem seu corte e seu chat.

    O gate sensor/alerta (T1.15, porte do ADR 0006 do scrapper-olx-ai) mora SO
    aqui: a varredura, a persistencia e a pontuacao seguem identicas para uma
    busca sensor, so o enfileiramento da Notification e cortado.
    """
    if not search.notify_enabled:  # sensor: alimenta a mediana em silencio
        return False
    if not search.baseline_done and not search.notify_backlog:
        # acervo anterior ao fim da propria baseline fica calado por padrao;
        # depois da baseline (baseline_done=True) este ramo nunca mais barra.
        return False
    if score < search.min_score or listing.reserved or listing.discarded:
        return False
    if not search.chat_id:
        return False
    pending = session.execute(select(Notification.id).where(
        Notification.listing_id == listing.id,
        Notification.search_id == search.id,
        Notification.status == "pending")).first()
    if pending is not None:
        return False
    sent_prices = session.execute(select(Notification.price_at).where(
        Notification.listing_id == listing.id,
        Notification.search_id == search.id,
        Notification.status == "sent")).scalars().all()
    for price in sent_prices:
        if price is not None and abs(price - listing.price) < 0.01:
            return False
    return True


def notificar_vinculo_novo(session, listing: Listing, search: Search,
                           enqueue=None) -> bool:
    """Busca que acabou de vincular um anuncio ja analisado alerta sem gastar IA.

    A extracao e por anuncio e ja aconteceu na busca que o viu primeiro; aqui so
    se aplica o corte desta busca ao veredito que ja existe.
    """
    if enqueue is None:
        from app.telegram import enqueue_alert as enqueue
    analysis = session.execute(
        select(Analysis)
        .where(Analysis.listing_id == listing.id, Analysis.status == "done",
               Analysis.score.is_not(None))
        .order_by(Analysis.id.desc()).limit(1)).scalars().first()
    if analysis is None:
        return False
    # A confirmacao premium veta o ENVIO, e o veto vale para toda busca que
    # vincular este anuncio depois, nao so para a primeira que o pontuou
    # (T1.14): sem este portao, uma segunda busca ligada ao mesmo anuncio
    # alertaria um anuncio que o juiz ja rejeitou explicitamente.
    if analysis.deal_confirmed is False:
        return False
    if not should_notify(session, listing, search, analysis.score):
        return False
    # Para esta busca o anuncio e novidade, qualquer que tenha sido o gatilho da
    # analise que a outra busca ja pagou.
    enqueue(session, listing, analysis, reason="new", search=search)
    return True


def _fechar_sem_ia(session, motivo: str) -> int:
    """Anuncio descartado ou fora do ar sai da fila sem gastar requisicao."""
    pendentes = session.execute(
        select(Analysis).join(Listing, Listing.id == Analysis.listing_id)
        .where(Analysis.status == "pending",
               or_(Listing.discarded.is_(True), Listing.status == "gone"))
    ).scalars().all()
    for analysis in pendentes:
        analysis.status = "skipped"
        analysis.verdict = motivo
        analysis.analyzed_at = utcnow()
    return len(pendentes)


def _lotes(analises: list[Analysis], tamanho: int) -> list[list[str]]:
    """Os ids do ciclo, agrupados por perfil e fatiados no tamanho do lote.

    Um lote pertence a UM perfil, sempre: o prompt carrega as regras e o schema
    daquele produto, e misturar perfis significaria mandar as regras de MacBook
    junto com um anuncio de oculos.
    """
    por_perfil: dict[str | None, list[str]] = {}
    for analysis in analises:
        por_perfil.setdefault(analysis.profile_key, []).append(
            analysis.listing_id)
    lotes: list[list[str]] = []
    for ids in por_perfil.values():
        for inicio in range(0, len(ids), max(1, tamanho)):
            lotes.append(ids[inicio:inicio + tamanho])
    return lotes


def _candidatos_a_confirmar(session, analises: list[Analysis]) -> list[tuple[Listing, Analysis]]:
    """As analises que estao prestes a alertar ALGUEM e ainda nao tem decisao
    do juiz (T1.14). So estas pagam a chamada premium: a mesma restricao do
    `_deal_decision`/`should_notify`, pontuada aqui de novo porque a decisao
    do juiz precisa saber quem esta de fato prestes a sair."""
    candidatos: list[tuple[Listing, Analysis]] = []
    for analysis in analises:
        if analysis.score is None or analysis.deal_confirmed is not None:
            continue
        listing = session.get(Listing, analysis.listing_id)
        if listing is None:
            continue
        for search in buscas_vinculadas(session, listing.id):
            if should_notify(session, listing, search, analysis.score):
                candidatos.append((listing, analysis))
                break
    return candidatos


def _resolver(sf, pool, cfg: Config, ids: list[str], enqueue, pontuar) -> None:
    """Pontua, confirma (o portao premium da T1.14) e notifica o que o lote
    acabou de extrair.

    A confirmacao roda ENTRE a pontuacao e o enfileiramento, so para quem vai
    de fato ser notificado (ADR 0026 da OLX): veta o ENVIO, nunca o numero (o
    score de `pontuar` ja esta gravado e nao muda aqui), e um juiz
    indisponivel nunca impede o alerta (fail-open, T1.14).
    """
    with sf() as s:
        analises = s.execute(
            select(Analysis).where(Analysis.listing_id.in_(ids),
                                   Analysis.status == "done")
            .order_by(Analysis.id)).scalars().all()
        for analysis in analises:
            listing = s.get(Listing, analysis.listing_id)
            pontuar(s, cfg, listing, analysis)
        s.commit()
        candidatos = _candidatos_a_confirmar(s, analises)

    if candidatos:
        try:
            confirm_batch(sf, pool, cfg, candidatos)
        except Exception:  # noqa: BLE001 - fail-open por decisao (o juiz veta
            # o envio, nunca o numero): erro de LLM aqui nao pode bloquear a
            # fila, so deixar os candidatos sem decisao (None).
            logger.warning("Confirmacao premium indisponivel para %d candidato(s)",
                           len(candidatos))

    with sf() as s:
        analises = s.execute(
            select(Analysis).where(Analysis.listing_id.in_(ids),
                                   Analysis.status == "done")
            .order_by(Analysis.id)).scalars().all()
        for analysis in analises:
            if analysis.score is None:
                continue
            # Veto explicito: tira da fila, com motivo (T1.14). Nunca chega
            # aqui por fail-open (fail-open e `None`, nao `False`).
            if analysis.deal_confirmed is False:
                continue
            listing = s.get(Listing, analysis.listing_id)
            for search in buscas_vinculadas(s, listing.id):
                if should_notify(s, listing, search, analysis.score):
                    enqueue(s, listing, analysis, reason=analysis.trigger,
                            search=search)
        s.commit()


def process_pending(sf, pool, cfg: Config, limit: int = 10, enqueue=None,
                    pontuar=None) -> int:
    """Um ciclo da fila de IA. `limit` e o teto de ANUNCIOS, nao de requisicoes.

    Devolve quantas analises sairam de `pending` (extraidas, recusadas ou
    fechadas sem IA).
    """
    if enqueue is None:
        from app.telegram import enqueue_alert as enqueue
    if pontuar is None:
        pontuar = score_analysis
    with sf() as s:
        feitos = _fechar_sem_ia(s, "pulado: anuncio descartado ou fora do ar")
        escolhidas = fila_por_perfil(
            s, _fila_pendente(),
            [Analysis.attempts, Analysis.created_at, Analysis.id], limit)
        lotes = _lotes(escolhidas, cfg.ai_batch_size)
        s.commit()
    for ids in lotes:
        with sf() as s:
            anuncios = [lst for lst in (s.get(Listing, i) for i in ids)
                        if lst is not None]
        try:
            feitos += extract_batch(sf, pool, cfg, anuncios)
        except AllProvidersExhausted:
            # Ninguem atendeu: a fila fica intacta, sem tentativa queimada, e o
            # proximo ciclo remonta o mesmo lote quando a cota renovar.
            break
        _resolver(sf, pool, cfg, ids, enqueue, pontuar)
    return feitos
