"""Retention: listings expire, raw payloads expire sooner, the database has a cap.

Everything here deletes permanently, so three guards apply:
- Floor: nothing newer than the price reference window is ever deleted.
  Losing comparables would silently skew scores.
- Only inactive listings: active ones carry the alert dedup in `notifications`,
  so deleting them would re-alert.
- Small batches, so the sweep is never blocked on a long transaction.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import timedelta
from math import ceil

from sqlalchemy import and_, delete, exists, func, null, or_, select, update
from sqlalchemy.orm import Session

from app import espaco, i18n
from app.assistente import no_idioma_do_dono
from app.config import Config
from app.db import devolver_paginas, utcnow
from app.i18n import _
from app.models import (
    Analysis,
    Listing,
    ListingSearch,
    Notification,
    PricePoint,
    Silencio,
)
from app.settings_store import set_setting
from app.silencios import apagar_silencios_velhos
from app.telegram import notify_ops

log = logging.getLogger(__name__)

# Each listing cascades into satellite tables, so batches stay small.
LOTE_RETENCAO = 500
# Limits count listings, not batches, so a small target is not rounded up.
MAX_RETENCAO_POR_RODADA = 10000
# A single-column UPDATE has no cascade, so batches can be larger.
LOTE_PAYLOAD = 2000
MAX_PAYLOAD_POR_RODADA = 20000

# Cooldown between cleanup runs.
REPOUSO_HORAS = 24
# Hard limit per size guard run, even under pressure.
TETO_MAX_POR_PASSAGEM = 20000


def _inativo():
    """Predicate for listings no longer for sale."""
    return or_(Listing.status == "gone", Listing.discarded.is_(True))


# --- payload pruning ----------------------------------------------------------


def _podar_coluna(session: Session, coluna, idade, corte, maximo: int | None) -> int:
    """Null one payload column in batches, up to `maximo` rows.

    A subquery picks the ids since SQLite's UPDATE has no LIMIT. `null()` writes
    SQL NULL even if the column becomes JSON, where `None` would loop forever.
    """
    total = 0
    while maximo is None or total < maximo:
        tamanho = LOTE_PAYLOAD if maximo is None else min(LOTE_PAYLOAD, maximo - total)
        alvo = (
            select(Listing.id)
            .where(idade < corte, coluna.is_not(None))
            .order_by(idade)
            .limit(tamanho)
            .scalar_subquery()
        )
        n = session.execute(
            update(Listing).where(Listing.id.in_(alvo)).values({coluna: null()}),
            execution_options={"synchronize_session": False},
        ).rowcount
        session.commit()
        total += n
        if n == 0:
            break
    if total:
        session.expunge_all()
        devolver_paginas(session)
    return total


def podar_payloads(
    session: Session, cfg: Config, maximo: int | None = MAX_PAYLOAD_POR_RODADA
) -> int:
    """Drop old raw API payloads; listing rows stay.

    `title`, `description` and `attrs` are kept since rescoring reads them. `raw`
    ages by `first_seen_at`, but `detail_raw` by `detail_fetched_at`, because live
    listings are re-detailed. Returns the number of columns cleared.
    """
    corte = utcnow() - timedelta(days=cfg.poda_payload_dias)
    n_raw = _podar_coluna(session, Listing.raw, Listing.first_seen_at, corte, maximo)
    n_detail = _podar_coluna(session, Listing.detail_raw, Listing.detail_fetched_at, corte, maximo)
    espaco.carimbar(session, espaco.CHAVE_ULTIMA_PODA)
    session.commit()
    if n_raw or n_detail:
        log.info("faxina: payload bruto zerado (%d raw, %d detail_raw)", n_raw, n_detail)
    return n_raw + n_detail


# --- listing retention --------------------------------------------------------


# Tables referencing `listings`. A test compares this with the schema's foreign
# keys, so a new table cannot be forgotten.
SATELITES = (PricePoint, Analysis, Notification, ListingSearch, Silencio)


def apagar_anuncios(session: Session, alvo) -> int:
    """Delete listings and their satellite rows, without committing.

    No foreign key uses CASCADE, so a table missing from `SATELITES` fails loudly.
    `alvo` is anything usable in `IN`. Returns the number of listings deleted.
    """
    opcoes = {"synchronize_session": False}
    for satelite in SATELITES:
        session.execute(
            delete(satelite).where(satelite.listing_id.in_(alvo)), execution_options=opcoes
        )
    return session.execute(
        delete(Listing).where(Listing.id.in_(alvo)), execution_options=opcoes
    ).rowcount


def _apagar_lote(session: Session, criterio, ordem, tamanho: int) -> int:
    """Delete one batch, commit and return freed pages.

    Ids are materialized once so every delete targets the same set.
    """
    ids = session.scalars(select(Listing.id).where(*criterio).order_by(ordem).limit(tamanho)).all()
    if not ids:
        return 0
    n = apagar_anuncios(session, list(ids))
    session.commit()
    # Deleted rows linger in the identity map with synchronize_session=False.
    session.expunge_all()
    devolver_paginas(session)
    return n


def apagar_em_lotes(session: Session, criterio, ordem, maximo: int | None) -> int:
    """Delete in batches until done or `maximo` listings (not batches) are removed."""
    total = 0
    while maximo is None or total < maximo:
        tamanho = LOTE_RETENCAO if maximo is None else min(LOTE_RETENCAO, maximo - total)
        n = _apagar_lote(session, criterio, ordem, tamanho)
        total += n
        if n == 0:
            break
    return total


DIAS_DE_REVISAO = 60


def _fora_da_revisao():
    """Exclude listings still needed for manual review (commented, marked or recent)."""
    corte = utcnow() - timedelta(days=DIAS_DE_REVISAO)
    comentado = (
        select(1)
        .where(Notification.listing_id == Listing.id, Notification.comentario.is_not(None))
        .exists()
    )
    recente = (
        select(1)
        .where(
            Notification.listing_id == Listing.id,
            Notification.status == "sent",
            Notification.sent_at >= corte,
        )
        .exists()
    )
    marcado = (
        select(1)
        .where(
            Silencio.listing_id == Listing.id,
            or_(Silencio.comentario.is_not(None), Silencio.devia_avisar.is_not(None)),
        )
        .exists()
    )
    return and_(~comentado, ~recente, ~marcado)


def _criterio_da_retencao(cfg: Config):
    """Inactive and unseen for longer than the retention period.

    The extra `first_seen_at` cut is redundant today but protects comparables if a
    future import or a bad clock breaks `last_seen_at >= first_seen_at`.
    """
    corte = utcnow() - timedelta(days=espaco.prazo_de_retencao(cfg))
    piso = utcnow() - timedelta(days=espaco.piso_de_seguranca(cfg))
    return (
        _inativo(),
        Listing.last_seen_at < corte,
        Listing.first_seen_at < piso,
        _fora_da_revisao(),
    )


def _criterio_dos_pulados(cfg: Config):
    """Inactive listings explicitly skipped (never accepted as a product) purge sooner."""
    corte = utcnow() - timedelta(days=max(1, cfg.retencao_pulados_dias))
    pulado = exists().where(
        Analysis.listing_id == Listing.id,
        Analysis.status == "skipped",
    )
    aceito = exists().where(
        Analysis.listing_id == Listing.id,
        Analysis.status == "done",
        Analysis.is_product.is_(True),
    )
    return (
        _inativo(),
        Listing.last_seen_at < corte,
        pulado,
        ~aceito,
        _fora_da_revisao(),
    )


def aplicar_retencao_pulados(
    session: Session, cfg: Config, maximo: int | None = MAX_RETENCAO_POR_RODADA
) -> int:
    """Delete expired inactive out-of-scope listings that never feed medians."""
    n = apagar_em_lotes(session, _criterio_dos_pulados(cfg), Listing.last_seen_at, maximo)
    if n:
        log.info(
            "retencao: %d anuncios pulados apagados (inativos ha mais de %d dias)",
            n,
            cfg.retencao_pulados_dias,
        )
    return n


def aplicar_retencao(
    session: Session, cfg: Config, maximo: int | None = MAX_RETENCAO_POR_RODADA
) -> int:
    """Delete expired inactive listings, oldest first."""
    n = apagar_em_lotes(session, _criterio_da_retencao(cfg), Listing.last_seen_at, maximo)
    n += aplicar_retencao_pulados(session, cfg, None if maximo is None else max(0, maximo - n))
    espaco.carimbar(session, espaco.CHAVE_ULTIMA_RETENCAO)
    session.commit()
    if n:
        log.info(
            "retencao: %d anuncios apagados (inativos sem serem vistos ha %d dias)",
            n,
            espaco.prazo_de_retencao(cfg),
        )
    return n


# --- size guard ---------------------------------------------------------------


@dataclass
class PassagemDoTeto:
    """What the size guard did, so the worker can report it."""

    banco_bytes: int
    teto_bytes: int
    acima_do_teto: bool
    em_repouso: bool = False
    meta: int = 0
    apagados: int = 0
    piso_bloqueou: bool = False


def guardiao_de_teto(session: Session, cfg: Config) -> PassagemDoTeto:
    """Delete oldest inactive listings when the database exceeds its cap.

    The target is computed once, at most once a day. Deleting until the size drops
    could wipe everything, since the file only shrinks after a WAL checkpoint.
    The floor is never lowered; `piso_bloqueou` reports when it stops the guard.
    """
    banco = espaco.tamanho_do_banco(cfg.db_path)
    teto = cfg.teto_banco_mb * espaco.MB
    if banco <= teto:
        return PassagemDoTeto(banco_bytes=banco, teto_bytes=teto, acima_do_teto=False)
    if espaco.em_repouso(session, espaco.CHAVE_ULTIMA_PASSAGEM_TETO, REPOUSO_HORAS):
        return PassagemDoTeto(
            banco_bytes=banco, teto_bytes=teto, acima_do_teto=True, em_repouso=True
        )

    total = session.scalar(select(func.count()).select_from(Listing)) or 0
    if total == 0:
        # Not a listings problem; return without starting the cooldown.
        return PassagemDoTeto(banco_bytes=banco, teto_bytes=teto, acima_do_teto=True)
    # 20% extra so the guard does not need to run every day.
    por_anuncio = banco / total
    meta = min(ceil((banco - teto) / por_anuncio * 1.2), TETO_MAX_POR_PASSAGEM)

    corte = utcnow() - timedelta(days=espaco.piso_de_seguranca(cfg))
    criterio = (_inativo(), Listing.first_seen_at < corte, _fora_da_revisao())
    apagados = apagar_em_lotes(session, criterio, Listing.first_seen_at, meta)

    espaco.carimbar(session, espaco.CHAVE_ULTIMA_PASSAGEM_TETO)
    session.commit()
    log.warning(
        "teto de espaco: banco em %d bytes contra teto de %d. Meta de "
        "%d anuncios, %d apagados (piso de %d dias).",
        banco,
        teto,
        meta,
        apagados,
        espaco.piso_de_seguranca(cfg),
    )
    return PassagemDoTeto(
        banco_bytes=banco,
        teto_bytes=teto,
        acima_do_teto=True,
        meta=meta,
        apagados=apagados,
        piso_bloqueou=apagados < meta,
    )


# --- full cleanup, as called by the worker ------------------------------------


def _tamanho_legivel(b: int) -> str:
    """Exact byte count followed by a rounded unit."""
    exato = i18n.inteiro(b)
    if b >= 1024 * espaco.MB:
        return f"{exato} bytes ({i18n.decimal(b / (1024 * espaco.MB))} GB)"
    return f"{exato} bytes ({b / espaco.MB:.0f} MB)"


def _avisar_virada_de_faixa(session: Session, faixa_agora: str, banco: int, cfg: Config) -> None:
    """Notify only when the size band changes; the state survives restarts."""
    anterior = espaco.lido_em(session, espaco.CHAVE_FAIXA_VIGENTE)
    if anterior == faixa_agora:
        return
    set_setting(session, espaco.CHAVE_FAIXA_VIGENTE, faixa_agora)
    if anterior is None:
        return  # first measurement, not a change
    with no_idioma_do_dono(session):
        if faixa_agora == "atencao":
            texto = _(
                "🟡 Banco de dados em %(banco)s, acima da faixa de atencao (%(faixa)s). "
                "Nada e apagado por isto. O teto e %(teto)s.",
                banco=_tamanho_legivel(banco),
                faixa=_tamanho_legivel(cfg.alerta_banco_mb * espaco.MB),
                teto=_tamanho_legivel(cfg.teto_banco_mb * espaco.MB),
            )
        elif faixa_agora == "alerta":
            texto = _(
                "🔴 Banco de dados em %(banco)s, acima do teto de %(teto)s. A partir de "
                "agora o bot apaga os anuncios mais antigos, do mais velho para o mais novo, "
                "ate uma vez por dia. Nenhum anuncio com menos de %(dias)s dias e tocado, "
                "e a varredura continua normalmente.",
                banco=_tamanho_legivel(banco),
                teto=_tamanho_legivel(cfg.teto_banco_mb * espaco.MB),
                dias=espaco.piso_de_seguranca(cfg),
            )
        else:
            # Back to normal: report recovery too.
            texto = _(
                "🟢 Banco de dados de volta ao normal: %(banco)s.", banco=_tamanho_legivel(banco)
            )
        notify_ops(session, texto)


def faxina_de_espaco(session: Session, cfg: Config) -> None:
    """Prune, apply retention, report the band and run the size guard.

    Pruning and retention run once a day; measuring is cheap and runs every time.
    """
    if not espaco.em_repouso(session, espaco.CHAVE_ULTIMA_PODA, REPOUSO_HORAS):
        podar_payloads(session, cfg)
    if not espaco.em_repouso(session, espaco.CHAVE_ULTIMA_RETENCAO, REPOUSO_HORAS):
        apagar_silencios_velhos(session)
        session.commit()
        aplicar_retencao(session, cfg)

    banco = espaco.tamanho_do_banco(cfg.db_path)
    _avisar_virada_de_faixa(session, espaco.faixa(banco, cfg), banco, cfg)
    session.commit()

    passagem = guardiao_de_teto(session, cfg)
    if passagem.apagados:
        with no_idioma_do_dono(session):
            notify_ops(
                session,
                _(
                    "🧹 Espaco: %(num)s anuncios antigos apagados para o banco voltar ao "
                    "teto (%(banco)s contra %(teto)s). So anuncios inativos com mais de "
                    "%(dias)s dias, do mais velho para o mais novo. A varredura nao parou.",
                    num=passagem.apagados,
                    banco=_tamanho_legivel(passagem.banco_bytes),
                    teto=_tamanho_legivel(passagem.teto_bytes),
                    dias=espaco.piso_de_seguranca(cfg),
                ),
                rotina=True,
            )
    if passagem.piso_bloqueou and not espaco.em_repouso(
        session, espaco.CHAVE_AVISO_DO_PISO, REPOUSO_HORAS
    ):
        espaco.carimbar(session, espaco.CHAVE_AVISO_DO_PISO)
        with no_idioma_do_dono(session):
            notify_ops(
                session,
                _(
                    "⚠️ Espaco: o banco esta em %(banco)s, acima do teto, e nao ha mais "
                    "anuncios antigos o bastante para apagar (o piso e %(dias)s dias, e abaixo "
                    "dele o que se perde e a regua que compara os precos). A varredura "
                    "continua. Aumente o teto no painel ou libere disco.",
                    banco=_tamanho_legivel(passagem.banco_bytes),
                    dias=espaco.piso_de_seguranca(cfg),
                ),
            )
    session.commit()
