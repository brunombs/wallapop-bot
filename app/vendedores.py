"""Fetches and caches seller profiles. The rule itself lives in `app.ai.vendedor`.

- Best effort: any failure leaves the seller unknown and the alert still goes out.
- Requests run outside DB sessions: with the anti-ban queue a lookup can take
  tens of seconds, and an open session would hold SQLite's write lock.
- Cached per seller, since one seller often has several listings.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Literal

from sqlalchemy import select

from app import limites
from app.ai.vendedor import avalia_vendedor, precisa_das_vendas
from app.db import MADRID, utcnow
from app.models import Listing, Seller
from app.wallapop.client import WallapopBlocked, WallapopError, WallapopNotFound

log = logging.getLogger(__name__)

# Same as `sweeps.REDETALHE_DIAS`: after a week the sales count is stale.
VALIDADE_DIAS = 7


class SellerQuotaExhausted(WallapopError):
    """The daily seller quota is used up; the request was not sent."""


EstadoVendedor = Literal["ready", "not_found", "temporary_failure", "quota_exhausted", "missing_id"]


@dataclass(frozen=True)
class ResultadoVendedor:
    estado: EstadoVendedor
    seller_id: str | None


def _de_epoch_ms(ms) -> datetime | None:
    """Epoch milliseconds to naive UTC. Missing stays None (0 would mean a 1970 account)."""
    if not isinstance(ms, (int, float)):
        return None
    return datetime.fromtimestamp(ms / 1000, UTC).replace(tzinfo=None)


def _vencido(vendedor: Seller, agora: datetime) -> bool:
    return vendedor.visto_em < agora - timedelta(days=VALIDADE_DIAS)


def _a_consultar(session, listing_ids: list[str], agora: datetime) -> list[str]:
    """Deduplicated sellers of these listings whose cache is missing or stale."""
    if not listing_ids:
        return []
    seller_ids = (
        session.execute(
            select(Listing.seller_id).where(
                Listing.id.in_(listing_ids), Listing.seller_id.is_not(None)
            )
        )
        .scalars()
        .all()
    )
    pendentes: list[str] = []
    for seller_id in dict.fromkeys(seller_ids):
        vendedor = session.get(Seller, seller_id)
        if vendedor is None or _vencido(vendedor, agora):
            pendentes.append(seller_id)
    return pendentes


def _retrato(
    client, seller_id: str, agora: datetime, retrato: dict | None = None
) -> tuple[EstadoVendedor, dict | None]:
    """Fetch what is missing, keeping the profile if only stats fail.

    `WallapopBlocked` propagates so the worker can apply the anti-ban cooldown.
    """
    if retrato is None:
        try:
            perfil = client.user_profile(seller_id)
        except WallapopNotFound:
            return "not_found", {"situacao": "sumiu"}
        except WallapopBlocked:
            raise
        except SellerQuotaExhausted:
            return "quota_exhausted", None
        except WallapopError as exc:
            log.warning("perfil do vendedor %s falhou: %s", seller_id, exc)
            return "temporary_failure", None
        retrato = {
            "situacao": "ok",
            "registrado_em": _de_epoch_ms(perfil.get("registrado_em_ms")),
            "tipo": perfil.get("tipo"),
            "perfil_raw": perfil.get("raw"),
        }
    # Old enough accounts are never suspicious, so stats are skipped.
    if not precisa_das_vendas(retrato["registrado_em"], agora):
        return "ready", retrato
    try:
        stats = client.user_stats(seller_id)
    except WallapopBlocked:
        raise
    except SellerQuotaExhausted:
        return "quota_exhausted", retrato
    except WallapopError as exc:
        # Keep the profile; NULL `vendas` makes the rule return "unknown".
        log.warning("stats do vendedor %s falharam: %s", seller_id, exc)
        return "temporary_failure", retrato
    retrato.update(
        vendas=stats.get("vendas"),
        avaliacoes=stats.get("avaliacoes"),
        denuncias=stats.get("denuncias"),
        nota=stats.get("nota"),
        stats_raw=stats.get("raw"),
    )
    return ("ready" if retrato["vendas"] is not None else "temporary_failure"), retrato


def _grava(session, seller_id: str, retrato: dict, agora: datetime) -> None:
    vendedor = session.get(Seller, seller_id)
    if vendedor is None:
        vendedor = Seller(id=seller_id)
        session.add(vendedor)
    vendedor.situacao = retrato["situacao"]
    vendedor.visto_em = agora
    if retrato["situacao"] != "ok":
        vendedor.veredito = avalia_vendedor(vendedor, agora)[0]
        return
    vendedor.registrado_em = retrato.get("registrado_em")
    vendedor.tipo = retrato.get("tipo")
    vendedor.vendas = retrato.get("vendas")
    vendedor.avaliacoes = retrato.get("avaliacoes")
    vendedor.denuncias = retrato.get("denuncias")
    vendedor.nota = retrato.get("nota")
    for coluna, payload in (
        ("perfil_raw", retrato.get("perfil_raw")),
        ("stats_raw", retrato.get("stats_raw")),
    ):
        if payload is not None:
            setattr(vendedor, coluna, json.dumps(payload, ensure_ascii=False))
    vendedor.veredito = avalia_vendedor(vendedor, agora)[0]


def consulta_vendedor(
    sf,
    client,
    seller_id: str | None,
    *,
    prioridade: Literal["alerta", "historico"],
    agora: datetime | None = None,
) -> ResultadoVendedor:
    """Look up one seller, using the cache and keeping quota reserved for live alerts.

    A "historico" lookup needs two free calls above the reserve.
    """
    if not seller_id:
        return ResultadoVendedor("missing_id", seller_id)
    # Quotas use the Madrid calendar day; age and cache use UTC.
    if agora is None:
        agora_cota = None
    else:
        instante_cota = agora if agora.tzinfo is not None else agora.replace(tzinfo=UTC)
        agora_cota = instante_cota.astimezone(MADRID)
    agora = agora or utcnow()
    visto_em = agora
    retrato = None
    with sf() as s:
        vendedor = s.get(Seller, seller_id)
        if vendedor is not None and not _vencido(vendedor, agora):
            if vendedor.situacao == "sumiu":
                return ResultadoVendedor("not_found", seller_id)
            if not precisa_das_vendas(vendedor.registrado_em, agora) or vendedor.vendas is not None:
                return ResultadoVendedor("ready", seller_id)
            # Fresh but incomplete: retry only stats without renewing `visto_em`.
            visto_em = vendedor.visto_em
            retrato = {
                "situacao": "ok",
                "registrado_em": vendedor.registrado_em,
                "tipo": vendedor.tipo,
            }
        if prioridade == "historico":
            cabe = limites.resta_vendedores_historico(s, agora_cota) >= 2
        else:
            cabe = limites.resta_vendedores(s, agora_cota) >= 1
        if not cabe:
            return ResultadoVendedor("quota_exhausted", seller_id)
    estado, retrato = _retrato(client, seller_id, agora, retrato)
    if retrato is not None:
        with sf() as s:
            _grava(s, seller_id, retrato, visto_em)
            s.commit()
    return ResultadoVendedor(estado, seller_id)


def atualiza_vendedores(
    sf, client, listing_ids: list[str], *, heartbeat=None, agora: datetime | None = None
) -> int:
    """Fetch and store the sellers of these listings; return how many were stored.

    Only `WallapopBlocked` propagates.
    """
    agora = agora or utcnow()
    with sf() as s:
        pendentes = _a_consultar(s, listing_ids, agora)
        cabem = limites.resta_vendedores(s, agora)
    if not pendentes or cabem <= 0:
        return 0
    consultados = 0
    for seller_id in pendentes[:cabem]:
        _estado, retrato = _retrato(client, seller_id, agora)
        # With a slow API a batch alone can exceed the 600 s watchdog.
        if heartbeat is not None:
            heartbeat()
        if retrato is None:
            continue
        with sf() as s:
            _grava(s, seller_id, retrato, agora)
            s.commit()
        consultados += 1
    return consultados
