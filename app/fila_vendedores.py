"""Seller lookup queue for pending alerts, with persisted retries and deadlines."""

from __future__ import annotations

import logging
from datetime import datetime, timedelta

from sqlalchemy import and_, exists, func, or_, select
from sqlalchemy.orm import aliased

from app.ai.analyze import motivo_do_silencio
from app.ai.vendedor import DIAS_DE_CONTA_NOVA, DIAS_DE_CONTA_NOVISSIMA
from app.assistente import no_idioma_do_dono
from app.centro import centro_efetivo
from app.db import utcnow
from app.models import Analysis, Listing, Notification, Search, Seller
from app.silencios import MOTIVO_CONTA_APAGADA, registrar_silencio
from app.telegram import _previous_price, render_alert
from app.vendedores import VALIDADE_DIAS, ResultadoVendedor, consulta_vendedor
from app.wallapop.client import WallapopBlocked

RETRY_AT_SECONDS = (0, 20, 60, 90)
SELLER_BACKFILL_INTERVAL_SECONDS = 120

log = logging.getLogger(__name__)


def _log_notification_transition(row: Notification, seller_result: str) -> None:
    """Log line correlating a queue release, without seller data."""
    log.info(
        "notification transition notification_id=%s status=%s "
        "seller_result=%s telegram_message_id=%s",
        row.id,
        row.status,
        seller_result,
        row.telegram_message_id,
    )


def _next_attempt(row: Notification, agora: datetime) -> datetime:
    return next(
        (
            row.created_at + timedelta(seconds=offset)
            for offset in RETRY_AT_SECONDS
            if row.created_at + timedelta(seconds=offset) > agora
        ),
        row.seller_deadline_at,
    )


def _apply_result(sf, notification_id: int, result: ResultadoVendedor, agora: datetime) -> None:
    with sf() as s:
        row = s.get(Notification, notification_id)
        if row is None or row.status != "waiting_seller":
            return
        if result.estado == "temporary_failure" and agora < row.seller_deadline_at:
            # Times are relative to enqueue, even across restarts or slow calls.
            row.seller_next_attempt_at = _next_attempt(row, agora)
            row.seller_error_kind = result.estado
            s.commit()
            _log_notification_transition(row, result.estado)
            return
        listing = s.get(Listing, row.listing_id)
        search = s.get(Search, row.search_id)
        analysis = s.execute(
            select(Analysis)
            .where(Analysis.listing_id == row.listing_id)
            .order_by(Analysis.id.desc())
            .limit(1)
        ).scalar_one_or_none()
        row.seller_error_kind = None if result.estado == "ready" else result.estado
        row.seller_next_attempt_at = None
        row.seller_deadline_at = None
        motivo = None
        if listing is not None and search is not None and analysis is not None:
            # `not_found`: a deleted account never alerts.
            motivo = (
                MOTIVO_CONTA_APAGADA
                if result.estado == "not_found"
                else motivo_do_silencio(s, listing, search, analysis)
            )
        if listing is None or search is None or analysis is None or motivo is not None:
            row.status = "filtered"
            registrar_silencio(s, listing, search, analysis, motivo)
        else:
            seller = s.get(Seller, listing.seller_id) if listing.seller_id else None
            with no_idioma_do_dono(s):
                row.text = render_alert(
                    listing,
                    analysis,
                    row.reason,
                    search,
                    seller=seller,
                    prev_price=_previous_price(s, listing.id),
                    # The mark, not the words: the language may have changed.
                    realert=row.text.startswith("🔻"),
                    seller_error_kind=row.seller_error_kind,
                    centro=centro_efetivo(s, search),
                )
            row.price_at = listing.price
            row.score = analysis.score
            row.status = "pending"
        s.commit()
        _log_notification_transition(row, result.estado)


def _release_expired(sf, agora: datetime) -> int:
    with sf() as s:
        expired = (
            s.execute(
                select(Notification.id).where(
                    Notification.status == "waiting_seller",
                    Notification.seller_deadline_at <= agora,
                )
            )
            .scalars()
            .all()
        )
    for nid in expired:
        _apply_result(sf, nid, ResultadoVendedor("temporary_failure", None), agora)
    return len(expired)


def processar_fila_vendedores(sf, client, agora: datetime | None = None, limite: int = 5) -> int:
    """Handle expired rows first, then up to `limite` live lookups."""
    agora_consulta = agora
    agora = agora or utcnow()
    processed = _release_expired(sf, agora)
    with sf() as s:
        ids = (
            s.execute(
                select(Notification.id)
                .where(
                    Notification.status == "waiting_seller",
                    Notification.seller_next_attempt_at <= agora,
                )
                .order_by(Notification.seller_next_attempt_at, Notification.id)
                .limit(limite)
            )
            .scalars()
            .all()
        )
    for nid in ids:
        instante = agora_consulta or utcnow()
        with sf() as s:
            row = s.get(Notification, nid)
            if row is None or row.status != "waiting_seller":
                continue
            listing = s.get(Listing, row.listing_id)
            seller_id = listing.seller_id if listing is not None else None
            vencido = instante >= row.seller_deadline_at
            if not vencido:
                row.seller_attempts += 1
                # Persisted before the request, so a crash still counts the attempt.
                row.seller_next_attempt_at = _next_attempt(row, instante)
            s.commit()
        processed += 1
        if vencido:
            _apply_result(sf, nid, ResultadoVendedor("temporary_failure", seller_id), instante)
            continue
        try:
            result = consulta_vendedor(
                sf, client, seller_id, prioridade="alerta", agora=agora_consulta
            )
        except WallapopBlocked:
            # On a block, keep waiting this cycle; the worker records the cooldown.
            with sf() as s:
                row = s.get(Notification, nid)
                if row is not None and row.status == "waiting_seller":
                    row.seller_error_kind = "temporary_failure"
                    s.commit()
            raise
        _apply_result(sf, nid, result, agora_consulta or utcnow())
    # A slow lookup may also expire rows outside the batch.
    return processed + _release_expired(sf, agora_consulta or utcnow())


def segundos_ate_proximo_vendedor(sf, agora: datetime | None = None) -> float | None:
    agora = agora or utcnow()
    with sf() as s:
        tentativa, prazo = s.execute(
            select(
                func.min(Notification.seller_next_attempt_at),
                func.min(Notification.seller_deadline_at),
            ).where(Notification.status == "waiting_seller")
        ).one()
    datas = [data for data in (tentativa, prazo) if data is not None]
    return max(0.0, (min(datas) - agora).total_seconds()) if datas else None


def _elegivel_backfill(live_sellers, agora: datetime):
    return (
        select(Listing.seller_id)
        .outerjoin(Seller, Seller.id == Listing.seller_id)
        .where(
            Listing.status == "active",
            Listing.discarded.is_(False),
            Listing.seller_id.is_not(None),
            Listing.seller_id != "",
            Listing.seller_id.not_in(live_sellers),
            or_(
                Seller.id.is_(None),
                Seller.visto_em < agora - timedelta(days=VALIDADE_DIAS),
                and_(
                    Seller.situacao == "ok",
                    Seller.vendas.is_(None),
                    Seller.registrado_em > agora - timedelta(days=DIAS_DE_CONTA_NOVA),
                    # Same range as `precisa_das_vendas`: a younger account is never
                    # asked for sales, so it would be picked again forever.
                    Seller.registrado_em <= agora - timedelta(days=DIAS_DE_CONTA_NOVISSIMA),
                ),
            ),
        )
        .order_by(Listing.first_seen_at.desc(), Listing.id)
        .limit(1)
    )


def backfill_um_vendedor(sf, client, agora: datetime | None = None) -> int:
    """Fill in one stored seller, prioritizing in-scope listings that feed medians.

    Skipped or rejected listings are excluded so the daily seller quota is not
    spent on out-of-scope ads.
    """
    agora_consulta = agora
    agora = agora or utcnow()
    if segundos_ate_proximo_vendedor(sf, agora) == 0:
        return 0
    with sf() as s:
        live_listing = aliased(Listing)
        live_sellers = (
            select(live_listing.seller_id)
            .join(Notification, Notification.listing_id == live_listing.id)
            .where(Notification.status == "waiting_seller", live_listing.seller_id.is_not(None))
        )
        base = _elegivel_backfill(live_sellers, agora)
        em_escopo = exists().where(
            Analysis.listing_id == Listing.id,
            Analysis.status == "done",
            Analysis.is_product.is_(True),
        )
        seller_id = s.execute(base.where(em_escopo)).scalar_one_or_none()
        if seller_id is None:
            sem_analise = ~exists().where(Analysis.listing_id == Listing.id)
            seller_id = s.execute(base.where(sem_analise)).scalar_one_or_none()
    if seller_id is None:
        return 0
    result = consulta_vendedor(sf, client, seller_id, prioridade="historico", agora=agora_consulta)
    return int(result.estado in ("ready", "not_found"))
