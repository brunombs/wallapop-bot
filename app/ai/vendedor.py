"""Suspicious seller: account under 7 days, or under 30 days with no sales.

Age is measured at the listing date, so old verdicts do not change over time.
"""

from __future__ import annotations

from datetime import datetime

SUSPEITO = "suspeito"
OK = "ok"
DESCONHECIDO = "desconhecido"

DIAS_DE_CONTA_NOVA = 30
# Suspicious even with sales, which are easy to fake.
DIAS_DE_CONTA_NOVISSIMA = 7

MOTIVO_CONTA_NOVA_SEM_VENDAS = "conta nova e sem nenhuma venda"
MOTIVO_CONTA_NOVISSIMA = "conta com menos de 7 dias"
MOTIVO_CONTA_SUMIU = "conta nao existe mais"
MOTIVO_SEM_REGISTRO = "sem data de registro"
MOTIVO_VENDAS_NAO_MEDIDAS = "vendas nao consultadas"
MOTIVO_SEM_VENDEDOR = "vendedor nao consultado"
MOTIVO_TEM_HISTORICO = "vendedor com vendas concluidas"
MOTIVO_CONTA_ESTABELECIDA = "conta com mais de 30 dias"


def idade_em_dias(registrado_em: datetime | None, agora: datetime) -> float | None:
    if registrado_em is None:
        return None
    return (agora - registrado_em).total_seconds() / 86400


def conta_nova(registrado_em: datetime | None, agora: datetime) -> bool:
    idade = idade_em_dias(registrado_em, agora)
    return idade is not None and idade < DIAS_DE_CONTA_NOVA


def data_do_anuncio(listing) -> datetime | None:
    """Listing publish date; falls back to first sighting when the API omits it."""
    if listing is None:
        return None
    return listing.posted_at or listing.first_seen_at


def precisa_das_vendas(registrado_em: datetime | None, agora: datetime) -> bool:
    """Whether /stats can change the verdict; skips most of those requests."""
    idade = idade_em_dias(registrado_em, agora)
    return idade is not None and DIAS_DE_CONTA_NOVISSIMA <= idade < DIAS_DE_CONTA_NOVA


def avalia_vendedor(seller, quando: datetime) -> tuple[str, str]:
    """Return (verdict, reason), with account age measured at `quando`."""
    if seller is None:
        return DESCONHECIDO, MOTIVO_SEM_VENDEDOR
    if seller.situacao == "sumiu":
        return DESCONHECIDO, MOTIVO_CONTA_SUMIU
    if seller.situacao != "ok":
        return DESCONHECIDO, MOTIVO_SEM_VENDEDOR
    if seller.registrado_em is None:
        return DESCONHECIDO, MOTIVO_SEM_REGISTRO
    if not conta_nova(seller.registrado_em, quando):
        return OK, MOTIVO_CONTA_ESTABELECIDA
    if idade_em_dias(seller.registrado_em, quando) < DIAS_DE_CONTA_NOVISSIMA:
        return SUSPEITO, MOTIVO_CONTA_NOVISSIMA
    # None means "not asked", 0 means "never sold"; `not` would flag the
    # seller we failed to measure.
    if seller.vendas is None:
        return DESCONHECIDO, MOTIVO_VENDAS_NAO_MEDIDAS
    if seller.vendas == 0:
        return SUSPEITO, MOTIVO_CONTA_NOVA_SEM_VENDAS
    return OK, MOTIVO_TEM_HISTORICO
