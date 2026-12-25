"""AI queue orchestration: who enters a batch and what happens to the result.

Extraction itself lives in `app/ai/extract.py`.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import timedelta

from sqlalchemy import and_, exists, or_, select, text
from sqlalchemy.orm import aliased

from app.ai.extract import ESPERA_ENTRE_TENTATIVAS_MIN, extract_batch
from app.ai.portao import _defeitos_extraidos, explica_alvo
from app.ai.providers import AllProvidersExhausted
from app.ai.score import SCORE_VERSION, rescore, score_analysis
from app.centro import centro_efetivo
from app.config import Config
from app.db import utcnow
from app.filtros_busca import filtros_efetivos
from app.i18n import N_
from app.lixo import motivo_do_anuncio
from app.models import Analysis, Listing, ListingSearch, Notification, Search
from app.products.base import (
    VEREDITO_FORA_DO_ESCOPO,
    VEREDITO_SEM_PALAVRA,
    VEREDITO_TITULO_NOVO,
)
from app.silencios import (
    MOTIVO_ANTES_DA_BASELINE,
    MOTIVO_CONTA_APAGADA,
    MOTIVO_DESCARTADO_NA_MAO,
    MOTIVO_JA_NA_FILA,
    MOTIVO_MESMO_PRECO,
    MOTIVO_PROFISSIONAL,
    MOTIVO_RESERVADO,
    MOTIVO_SEM_DESTINO,
    MOTIVO_SEM_ENVIO,
    MOTIVO_SENSOR,
    MOTIVO_SUMIU,
    MOTIVO_VENDEDOR_SUSPEITO,
    registrar_silencio,
)

logger = logging.getLogger(__name__)

# How long a listing waits for its detail before being analyzed without it. The
# request budget may not cover every new listing, and sweeps only fetch details
# right after creating them, so waiting longer just delays the alert.
ESPERA_POR_DETALHE_MIN = 3

# Rescores per cycle: free of quota, but the database is large and cycles are short.
REPONTUACAO_POR_CICLO = 50
REPONTUACAO_COOLDOWN = timedelta(hours=6)

# Rotates which profile starts, so leftovers do not always go to the same one
# when the limit is smaller than the number of profiles.
_volta = 0


def _do_perfil(base, chave: str | None):
    """`base` restricted to one profile (NULL needs its own branch)."""
    if chave is None:
        return base.where(Analysis.profile_key.is_(None))
    return base.where(Analysis.profile_key == chave)


def perfis_com_fila(session, base) -> list[str | None]:
    """Profiles with work in this queue.

    Shared with batch sizing so the limit and the split never diverge.
    """
    coluna = base.with_only_columns(Analysis.profile_key).order_by(None)
    return list(session.execute(coluna.distinct()).scalars().all())


def fila_por_perfil(session, base, ordenacao, limite: int, lote: int = 1) -> list[Analysis]:
    """Up to `limite` analyses from `base`, split fairly between profiles.

    Ordering by date alone lets one large search starve the others. Unused
    share goes to profiles that still have work.
    """
    global _volta
    if limite <= 0:
        return []
    if lote > 1:
        return _fila_em_lotes_cheios(session, base, ordenacao, limite, lote)

    perfis = perfis_com_fila(session, base)
    if len(perfis) <= 1:
        return list(session.execute(base.order_by(*ordenacao).limit(limite)).scalars().all())

    _volta += 1
    ordem = sorted(perfis, key=lambda k: (k is None, k or ""))
    desloc = _volta % len(ordem)
    ordem = ordem[desloc:] + ordem[:desloc]

    cota = max(1, limite // len(ordem))
    escolhidas: list[Analysis] = []
    vistas: set[int] = set()
    for chave in ordem:
        for analysis in session.execute(
            _do_perfil(base, chave).order_by(*ordenacao).limit(cota)
        ).scalars():
            escolhidas.append(analysis)
            vistas.add(analysis.id)

    # Second pass: hand unused share to profiles with queued work.
    sobra = limite - len(escolhidas)
    if sobra > 0:
        escolhidas.extend(
            session.execute(
                base.where(Analysis.id.not_in(vistas)).order_by(*ordenacao).limit(sobra)
            ).scalars()
        )

    # `max(1, ...)` can push the sum over the limit; cut back to it.
    return escolhidas[:limite]


def _fila_em_lotes_cheios(session, base, ordenacao, limite: int, lote: int) -> list[Analysis]:
    """Same fairness counted in calls, not listings.

    Quota is per request, so a half-full batch costs double: each profile gets
    a whole batch and rotation passes the turn on the next cycle.
    """
    global _volta
    chamadas = max(1, -(-limite // lote))
    ordem = sorted(perfis_com_fila(session, base), key=lambda k: (k is None, k or ""))
    if not ordem:
        return []
    _volta += 1
    desloc = _volta % len(ordem)
    ordem = ordem[desloc:] + ordem[:desloc]

    escolhidas: list[Analysis] = []
    vistas: set[int] = set()
    while chamadas > 0:
        andou = False
        for chave in ordem:
            if chamadas <= 0:
                break
            consulta = _do_perfil(base, chave)
            if vistas:
                consulta = consulta.where(Analysis.id.not_in(vistas))
            pegou = list(session.execute(consulta.order_by(*ordenacao).limit(lote)).scalars())
            if not pegou:
                continue
            escolhidas.extend(pegou)
            vistas.update(a.id for a in pegou)
            chamadas -= 1
            andou = True
        if not andou:
            break
    return escolhidas


def envio_dispensado_em_sql():
    """SQL condition: some search covering this listing does not require shipping.

    Must agree with `sweeps.alguma_busca_dispensa_envio`, or a listing gets
    queued and never leaves, or leaves and never alerts.
    """
    return (
        select(1)
        .select_from(ListingSearch)
        .join(Search, Search.id == ListingSearch.search_id)
        .where(ListingSearch.listing_id == Listing.id, ~Search.exige_envio)
        .exists()
    )


def fila_pendente():
    """Analyses ready for a batch: detail fetched, or waited too long for it.

    The shipping filter must match the one in `sweeps.enfileirar_analise`.
    """
    agora = utcnow()
    limite_de_espera = agora - timedelta(minutes=ESPERA_POR_DETALHE_MIN)
    entre_tentativas = [
        and_(Analysis.attempts == n, Analysis.analyzed_at > agora - timedelta(minutes=minutos))
        for n, minutos in ESPERA_ENTRE_TENTATIVAS_MIN.items()
    ]
    return (
        select(Analysis)
        .join(Listing, Listing.id == Analysis.listing_id)
        .where(
            Analysis.status == "pending",
            or_(Listing.shipping.is_(True), envio_dispensado_em_sql()),
            Listing.discarded.is_(False),
            Listing.status != "gone",
            or_(Listing.detail_fetched.is_(True), Analysis.created_at <= limite_de_espera),
            or_(Analysis.analyzed_at.is_(None), ~or_(*entre_tentativas)),
        )
    )


def buscas_vinculadas(session, listing_id: str) -> list[Search]:
    """Live searches covering the listing, oldest first."""
    return list(
        session.execute(
            select(Search)
            .join(ListingSearch, ListingSearch.search_id == Search.id)
            .where(
                ListingSearch.listing_id == listing_id,
                Search.active.is_(True),
                Search.archived.is_(False),
            )
            .order_by(Search.created_at, Search.id)
        )
        .scalars()
        .all()
    )


def _analise_pode_notificar_busca(session, analysis: Analysis, search: Search) -> bool:
    """A baseline sensor never turns another baseline's listings into alerts."""
    if analysis.trigger != "sensor_baseline":
        return True
    vinculo = session.get(ListingSearch, (analysis.listing_id, search.id))
    return vinculo is not None and not vinculo.discovered_in_baseline


def _motivo_do_vendedor(session, listing: Listing, search: Search) -> str | None:
    """Block deleted accounts always, and suspicious new accounts when enabled.

    Age is judged at the listing date, not from `Seller.veredito`, so the
    verdict does not change as the account ages. Unknown never silences.
    """
    if listing.seller_id is None:
        return None
    from app.ai.vendedor import SUSPEITO, avalia_vendedor, data_do_anuncio
    from app.models import Seller

    vendedor = session.get(Seller, listing.seller_id)
    if vendedor is not None and vendedor.situacao == "sumiu":
        return MOTIVO_CONTA_APAGADA
    if (
        vendedor is not None
        and vendedor.tipo == "professional"
        and filtros_efetivos(search)["bloquear_profissional"]
    ):
        return MOTIVO_PROFISSIONAL
    if not search.bloquear_vendedor_suspeito:
        return None
    quando = data_do_anuncio(listing) or utcnow()
    if avalia_vendedor(vendedor, quando)[0] == SUSPEITO:
        return MOTIVO_VENDEDOR_SUSPEITO
    return None


def _motivo_do_estado(listing: Listing, search: Search) -> str | None:
    """Reasons read from the search settings and the listing state."""
    if listing.shipping is not True and search.exige_envio:
        return MOTIVO_SEM_ENVIO
    if not search.notify_enabled:  # sensor search: feeds the median silently
        return MOTIVO_SENSOR
    if not search.baseline_done and not search.notify_backlog:
        # Listings from before the baseline finished stay silent by default.
        return MOTIVO_ANTES_DA_BASELINE
    if listing.discarded:
        return MOTIVO_DESCARTADO_NA_MAO
    if listing.reserved:
        return MOTIVO_RESERVADO
    if listing.status not in (None, "active"):
        # Rescoring the history visits many listings that are already gone.
        return MOTIVO_SUMIU
    return None


def _motivo_do_historico(session, listing: Listing, search: Search) -> str | None:
    """Reasons from notifications the pair already has."""
    pending = session.execute(
        select(Notification.id).where(
            Notification.listing_id == listing.id,
            Notification.search_id == search.id,
            Notification.status == "pending",
        )
    ).first()
    if pending is not None:
        return MOTIVO_JA_NA_FILA
    sent_prices = (
        session.execute(
            select(Notification.price_at).where(
                Notification.listing_id == listing.id,
                Notification.search_id == search.id,
                Notification.status == "sent",
            )
        )
        .scalars()
        .all()
    )
    for price in sent_prices:
        if price is not None and abs(price - listing.price) < 0.01:
            return MOTIVO_MESMO_PRECO
    return None


def motivo_do_silencio(session, listing: Listing, search: Search, analysis: Analysis) -> str | None:
    """Why the (listing, search) pair does not alert; None means it can.

    The only source of the reason.
    Silent "sensor" searches are cut here only; sweeping and scoring still run.
    """
    motivo = _motivo_do_estado(listing, search)
    if motivo is not None:
        return motivo
    ok, motivo = explica_alvo(search, listing, analysis, centro_efetivo(session, search))
    if not ok:
        return motivo
    motivo_vendedor = _motivo_do_vendedor(session, listing, search)
    if motivo_vendedor is not None:
        return motivo_vendedor
    # Ask the router, not `search.chat_id`: an empty chat_id is normal (global
    # chat, per-search topic). Local import avoids a cycle with app.telegram.
    from app.telegram import resolve_route

    if not resolve_route(session, search)[0]:
        return MOTIVO_SEM_DESTINO
    return _motivo_do_historico(session, listing, search)


def _price_drop_action(
    status: str | None, drop_pct: float, realert_pct: float, discarded_manual: bool
) -> str:
    """What to do with the pair's Notification when the price drops.

    - manually discarded: "skip", always;
    - never notified (status None): "enqueue", no drop threshold needed;
    - "failed": "reopen", the failure was in sending;
    - "sent" and drop >= the search's `price_drop_pct`: "realert";
    - anything else: "skip".
    """
    if discarded_manual:
        return "skip"
    if status is None:
        return "enqueue"
    if status == "failed":
        return "reopen"
    if status == "sent" and drop_pct >= realert_pct:
        return "realert"
    return "skip"


def _queda_do_par(notif: Notification | None, listing: Listing, drop_global: float) -> float:
    """Price drop since the last message sent for this (listing, search) pair.

    Measured from what the user last saw, so gradual cuts add up. Without a
    sent message, falls back to the global drop.
    """
    if notif is None or notif.status != "sent" or not notif.price_at:
        return drop_global
    return 100 * (notif.price_at - listing.price) / notif.price_at


@dataclass(frozen=True)
class PriceDropWork:
    listing_id: str
    previous_price: float


def _ultima_concluida(session, listing_id):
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


def prepare_price_drop(
    session, cfg: Config, listing: Listing, previous_price: float | None
) -> PriceDropWork | None:
    """Record the work without network; with no extraction yet, request one."""
    if (
        not previous_price
        or listing.price >= previous_price
        or _ultima_concluida(session, listing.id) is None
    ):
        return None
    return PriceDropWork(listing.id, previous_price)


def _candidaturas_da_queda(session, listing, analysis, previous_price):
    drop_pct = 100 * (previous_price - listing.price) / previous_price
    candidatos = []
    for search in buscas_vinculadas(session, listing.id):
        if not search.notify_enabled:  # sensor searches never realert
            continue
        notif = (
            session.execute(
                select(Notification).where(
                    Notification.listing_id == listing.id, Notification.search_id == search.id
                )
            )
            .scalars()
            .first()
        )
        action = _price_drop_action(
            notif.status if notif else None,
            _queda_do_par(notif, listing, drop_pct),
            search.price_drop_pct,
            listing.discarded,
        )
        if action == "skip":
            continue
        motivo = motivo_do_silencio(session, listing, search, analysis)
        if motivo is not None:
            registrar_silencio(session, listing, search, analysis, motivo)
            continue
        candidatos.append((search.id, action))
    return candidatos


def _pontuar_sem_travar(session, cfg, listing, analysis, pontuar) -> bool:
    """Score from plain reads and only then take the write lock. Caller commits.

    The medians are slow, and after a flush they would hold every other writer.
    Without the lock another thread can store a new price, or the score of a
    price drop, in the meantime; then score again from fresh rows, holding it.
    Returns False if the analysis was deleted.
    """
    lido = (listing.price, analysis.scored_at)
    with session.no_autoflush:
        pontuar(session, cfg, listing, analysis)
        session.execute(text("BEGIN IMMEDIATE"))
        atual = session.execute(
            select(Listing.price, Analysis.scored_at)
            .join(Analysis, Analysis.listing_id == Listing.id)
            .where(Analysis.id == analysis.id)
        ).first()
        if atual is None:
            session.rollback()
            return False
        if tuple(atual) != lido:
            session.refresh(listing)
            session.refresh(analysis)
            pontuar(session, cfg, listing, analysis)
    return True


def _repontuar_queda(sf, cfg, work, pontuar):
    with sf() as s:
        listing = s.get(Listing, work.listing_id)
        analysis = _ultima_concluida(s, work.listing_id)
        if listing is None or analysis is None or listing.price >= work.previous_price:
            return None
        if not _pontuar_sem_travar(s, cfg, listing, analysis, pontuar):
            return None
        candidatos = _candidaturas_da_queda(s, listing, analysis, work.previous_price)
        analysis_id = analysis.id
        s.commit()
        return analysis_id if candidatos else None


def finish_price_drops(sf, cfg: Config, works: list[PriceDropWork], *, pontuar=None) -> int:
    """Rescore, close the session and re-check each pair before notifying."""
    from app.telegram import enqueue_alert

    if pontuar is None:
        pontuar = score_analysis
    count = 0
    # A page may repeat a listing: the first old price is the origin of the
    # drop, and each pair is queued once.
    por_anuncio = {}
    for work in works:
        por_anuncio.setdefault(work.listing_id, work)
    for work in por_anuncio.values():
        analysis_id = _repontuar_queda(sf, cfg, work, pontuar)
        if analysis_id is None:
            continue
        with sf() as s:
            listing = s.get(Listing, work.listing_id)
            analysis = _ultima_concluida(s, work.listing_id)
            if (
                listing is None
                or analysis is None
                or analysis.id != analysis_id
                or listing.price >= work.previous_price
            ):
                continue
            for search_id, action in _candidaturas_da_queda(
                s, listing, analysis, work.previous_price
            ):
                enqueue_alert(
                    s,
                    listing,
                    analysis,
                    reason=("new" if action == "enqueue" else "price_drop"),
                    search=s.get(Search, search_id),
                    realert=action == "realert",
                )
                count += 1
            s.commit()
    return count


def notificar_vinculo_novo(sf, listing_id: str, search_id: int, enqueue=None) -> bool:
    """Apply a new search to an existing extraction, without calling the LLM."""
    if enqueue is None:
        from app.telegram import enqueue_alert as enqueue
    # The listing is new to this search, whatever triggered the analysis.
    with sf() as session:
        analysis = _ultima_concluida(session, listing_id)
        listing = session.get(Listing, listing_id)
        search = session.get(Search, search_id)
        if analysis is None or listing is None or search is None:
            return False
        motivo = motivo_do_silencio(session, listing, search, analysis)
        if motivo is not None:
            # Without this commit the silence record would be lost.
            registrar_silencio(session, listing, search, analysis, motivo)
            session.commit()
            return False
        enqueue(session, listing, analysis, reason="new", search=search)
        session.commit()
        return True


def reavaliar_anuncio(sf, listing_id: str) -> int:
    """Re-check after a reservation drops or a gone listing returns.

    Pairs with a pending or sent alert are skipped: a state change alone does
    not justify a second message.
    """
    from app.telegram import enqueue_alert

    with sf() as session:
        analysis = _ultima_concluida(session, listing_id)
        listing = session.get(Listing, listing_id)
        if analysis is None or listing is None:
            return 0
        n = 0
        for search in buscas_vinculadas(session, listing_id):
            if not _analise_pode_notificar_busca(session, analysis, search):
                continue
            ja = (
                session.execute(
                    select(Notification.status).where(
                        Notification.listing_id == listing_id, Notification.search_id == search.id
                    )
                )
                .scalars()
                .first()
            )
            if ja not in (None, "filtered", "failed"):
                continue
            motivo = motivo_do_silencio(session, listing, search, analysis)
            if motivo is None:
                enqueue_alert(session, listing, analysis, reason="new", search=search)
                n += 1
            else:
                registrar_silencio(session, listing, search, analysis, motivo)
        session.commit()
        return n


def veredito_em_sql(analise):
    """SQL condition: `analise` is a verdict that returning online does not erase.

    Shared by sweeps and the queue. Takes the entity or an alias for subqueries.
    """
    return or_(
        analise.status == "done",
        and_(
            analise.status == "skipped",
            or_(
                analise.is_product.is_(False),
                analise.verdict.in_((VEREDITO_FORA_DO_ESCOPO, VEREDITO_SEM_PALAVRA)),
            ),
        ),
    )


MOTIVO_REPETICAO = N_("pulado: anuncio ja tinha veredito")


def _fechar_repeticoes(session, heartbeat=None) -> int:
    """Close, without the LLM, pending analyses of listings that already have a verdict.

    The one legitimate reopening, a new title after a refusal, is marked
    `VEREDITO_TITULO_NOVO` and passes.
    """
    anterior = aliased(Analysis)
    pendentes = (
        session.execute(
            select(Analysis).where(
                Analysis.status == "pending",
                or_(Analysis.verdict.is_(None), Analysis.verdict != VEREDITO_TITULO_NOVO),
                exists().where(
                    anterior.listing_id == Analysis.listing_id,
                    anterior.id != Analysis.id,
                    veredito_em_sql(anterior),
                ),
            )
        )
        .scalars()
        .all()
    )
    for analysis in pendentes:
        if heartbeat is not None:
            heartbeat()
        analysis.status = "skipped"
        analysis.verdict = MOTIVO_REPETICAO
        analysis.analyzed_at = utcnow()
    return len(pendentes)


def _fechar_sem_ia(session, motivo: str, heartbeat=None) -> int:
    """Discarded or gone listings leave the queue without spending a request."""
    pendentes = (
        session.execute(
            select(Analysis)
            .join(Listing, Listing.id == Analysis.listing_id)
            .where(
                Analysis.status == "pending",
                or_(Listing.discarded.is_(True), Listing.status == "gone"),
            )
        )
        .scalars()
        .all()
    )
    for analysis in pendentes:
        if heartbeat is not None:
            heartbeat()
        analysis.status = "skipped"
        analysis.verdict = motivo
        analysis.analyzed_at = utcnow()
    return len(pendentes)


def _lotes(analises: list[Analysis], tamanho: int) -> list[list[str]]:
    """Ids grouped by profile and chunked: the prompt carries one profile's rules."""
    por_perfil: dict[str | None, list[str]] = {}
    for analysis in analises:
        por_perfil.setdefault(analysis.profile_key, []).append(analysis.listing_id)
    lotes: list[list[str]] = []
    for ids in por_perfil.values():
        for inicio in range(0, len(ids), max(1, tamanho)):
            lotes.append(ids[inicio : inicio + tamanho])
    return lotes


def _avisar_buscas(session, listing: Listing, analysis: Analysis, enqueue) -> None:
    """Alert or record the silence for every search covering the listing."""
    for search in buscas_vinculadas(session, listing.id):
        if not _analise_pode_notificar_busca(session, analysis, search):
            continue
        motivo = motivo_do_silencio(session, listing, search, analysis)
        if motivo is None:
            reason = "new" if analysis.trigger == "sensor_baseline" else analysis.trigger
            enqueue(session, listing, analysis, reason=reason, search=search)
        else:
            registrar_silencio(session, listing, search, analysis, motivo)


def _avisar_sem_perder_a_nota(session, listing: Listing, analysis: Analysis, enqueue) -> None:
    """A listing that breaks the alert keeps its score, or it would be rescored
    first on every cycle and hold back the ones behind it."""
    listing_id = listing.id
    try:
        with session.begin_nested():
            _avisar_buscas(session, listing, analysis, enqueue)
    except Exception:  # noqa: BLE001
        logger.exception("Aviso do anuncio %s quebrou; a nota fica salva", listing_id)


def _resolver(sf, cfg: Config, ids: list[int], enqueue, pontuar, heartbeat=None) -> None:
    """Score and notify what the batch just extracted.

    Score and alert go in one commit per listing: a stored score is not picked
    up again, so dying between the two would lose the alert.
    """
    for analysis_id in sorted(set(ids)):
        if heartbeat is not None:
            heartbeat()
        # No write transaction spans the scoring of the next listing.
        with sf() as s:
            analysis = s.get(Analysis, analysis_id)
            if analysis is None or analysis.status != "done":
                continue
            listing = s.get(Listing, analysis.listing_id)
            if listing is None:
                continue
            if not _pontuar_sem_travar(s, cfg, listing, analysis, pontuar):
                continue
            listing.lixo = motivo_do_anuncio(
                listing.title,
                listing.description,
                analysis.profile_key,
                _defeitos_extraidos(analysis),
            )
            _avisar_sem_perder_a_nota(s, listing, analysis, enqueue)
            s.commit()


def repontuar_pendentes(
    sf, cfg: Config, limite: int = REPONTUACAO_POR_CICLO, enqueue=None, pontuar=None, heartbeat=None
) -> int:
    """Rescore analyses still waiting for comparables, as the sample grows.

    Pure database work. `carona` is included with `none` because a new search
    changes both answers. Capped per cycle, oldest `scored_at` first; without a
    score each analysis waits six hours. The version branch re-derives old
    results (including `ambiguous`) once after a SCORE_VERSION bump.
    """
    if enqueue is None:
        from app.telegram import enqueue_alert as enqueue
    if pontuar is None:
        pontuar = rescore
    cutoff = utcnow() - REPONTUACAO_COOLDOWN
    with sf() as s:
        # Three disjoint queries instead of one OR, which made SQLite read every
        # done analysis. Each uses `ix_analyses_repontuacao`.
        ramos = (
            (Analysis.score_version.is_(None),),
            (Analysis.score_version < SCORE_VERSION,),
            (
                Analysis.score_version == SCORE_VERSION,
                Analysis.score.is_(None),
                Analysis.ref_kind.in_(("none", "carona")),
                or_(Analysis.scored_at.is_(None), Analysis.scored_at < cutoff),
            ),
        )
        ids = []
        for condicoes in ramos:
            if len(ids) >= limite:
                break
            ids += (
                s.execute(
                    select(Analysis.id)
                    .where(Analysis.status == "done", *condicoes)
                    .order_by(Analysis.scored_at, Analysis.id)
                    .limit(limite - len(ids))
                )
                .scalars()
                .all()
            )
    if not ids:
        return 0
    # Same path as extraction, with heartbeat so slow rescores do not trip the
    # watchdog.
    _resolver(sf, cfg, ids, enqueue, pontuar, heartbeat=heartbeat)
    return len(ids)


def process_pending(
    sf, pool, cfg: Config, limit: int = 10, enqueue=None, pontuar=None, heartbeat=None
) -> int:
    """One AI queue cycle. `limit` caps listings, rounded up to whole batches.

    Returns how many analyses left `pending` (extracted, refused or closed).
    """
    if enqueue is None:
        from app.telegram import enqueue_alert as enqueue
    if pontuar is None:
        pontuar = score_analysis
    with sf() as s:
        feitos = _fechar_sem_ia(s, "pulado: anuncio descartado ou fora do ar", heartbeat=heartbeat)
        feitos += _fechar_repeticoes(s, heartbeat=heartbeat)
        escolhidas = fila_por_perfil(
            s,
            fila_pendente(),
            # Newest first: good offers vanish in minutes. Failed ones go last.
            [Analysis.attempts, Analysis.created_at.desc(), Analysis.id.desc()],
            limit,
            lote=max(1, cfg.ai_batch_size),
        )
        # Keep the exact ids chosen; re-querying by listing would include
        # sibling analyses beyond the limit.
        lotes = [
            (ids, [a.id for a in escolhidas if a.listing_id in ids])
            for ids in _lotes(escolhidas, cfg.ai_batch_size)
        ]
        s.commit()
    for ids, analysis_ids in lotes:
        with sf() as s:
            anuncios = [lst for lst in (s.get(Listing, i) for i in ids) if lst is not None]
        try:
            feitos += extract_batch(sf, pool, cfg, anuncios, heartbeat=heartbeat)
        except AllProvidersExhausted:
            # Nobody answered: leave the queue intact, no attempt spent.
            break
        _resolver(sf, cfg, analysis_ids, enqueue, pontuar, heartbeat=heartbeat)
    return feitos
