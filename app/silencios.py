"""Silences: listings near the price ceiling that did not alert, and why.

Imports only models, db and the pure `app.ai.portao`: `app.telegram` and
`app.ai.analyze` import this module, so it must not import them.
"""

from __future__ import annotations

from datetime import timedelta

from sqlalchemy import and_, delete, or_, select
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from app.ai.portao import teto_e_margem
from app.db import utcnow
from app.i18n import N_
from app.models import Silencio

MOTIVO_SEM_ENVIO = N_("anuncio sem envio e a busca exige")
MOTIVO_SENSOR = N_("busca que só coleta preços")
MOTIVO_ANTES_DA_BASELINE = N_("já estava à venda na primeira leitura")
MOTIVO_DESCARTADO_NA_MAO = N_("descartado no painel")
MOTIVO_RESERVADO = N_("anuncio reservado")
MOTIVO_SUMIU = N_("anuncio fora do ar")
MOTIVO_VENDEDOR_SUSPEITO = N_("vendedor suspeito (conta nova)")
MOTIVO_CONTA_APAGADA = N_("conta do vendedor apagada")
MOTIVO_PROFISSIONAL = N_("anuncio de loja ou vendedor profissional")
MOTIVO_SEM_DESTINO = N_("busca sem chat de destino")
MOTIVO_JA_NA_FILA = N_("alerta ja na fila")
MOTIVO_MESMO_PRECO = N_("ja avisado neste preco")

# Transient states and manual decisions are not recorded.
NAO_REGISTRA = frozenset(
    {
        MOTIVO_SENSOR,
        MOTIVO_ANTES_DA_BASELINE,
        MOTIVO_SUMIU,
        MOTIVO_JA_NA_FILA,
        MOTIVO_MESMO_PRECO,
        MOTIVO_DESCARTADO_NA_MAO,
    }
)
DIAS_DO_SILENCIO = 60


def na_faixa_do_teto(search, listing, analysis) -> bool:
    """Price within the ceiling plus margin (reduced for a cracked back)."""
    if search.teto_eur is None or not listing.price or listing.price <= 0:
        return False
    teto, margem = teto_e_margem(search, listing, analysis)
    if teto is None:
        return False
    return listing.price <= teto * (1 + margem / 100)


def registrar_silencio(session, listing, search, analysis, motivo) -> bool:
    """Upsert the pair without committing. Returns whether it wrote."""
    if (
        not motivo
        or motivo in NAO_REGISTRA
        or listing is None
        or search is None
        or analysis is None
    ):
        return False
    if not na_faixa_do_teto(search, listing, analysis):
        return False
    agora = utcnow()
    t = Silencio.__table__
    stmt = sqlite_insert(t).values(
        listing_id=listing.id,
        search_id=search.id,
        motivo=motivo,
        price_at=listing.price,
        score=analysis.score,
        criado_em=agora,
        atualizado_em=agora,
    )
    stmt = stmt.on_conflict_do_update(
        index_elements=["listing_id", "search_id"],
        set_={
            "motivo": stmt.excluded.motivo,
            "price_at": stmt.excluded.price_at,
            "score": stmt.excluded.score,
            "atualizado_em": stmt.excluded.atualizado_em,
        },
        # Rewrite only on change, and never a reviewed row.
        where=and_(
            t.c.comentario.is_(None),
            t.c.devia_avisar.is_(None),
            or_(
                t.c.motivo != stmt.excluded.motivo,
                t.c.price_at.is_distinct_from(stmt.excluded.price_at),
            ),
        ),
    )
    session.execute(stmt)
    return True


_LOTE_SILENCIOS = 1000


def apagar_silencios_velhos(session) -> int:
    """Delete old unreviewed silences in batches, without committing."""
    corte = utcnow() - timedelta(days=DIAS_DO_SILENCIO)
    total = 0
    while True:
        ids = session.scalars(
            select(Silencio.id)
            .where(
                Silencio.atualizado_em < corte,
                Silencio.comentario.is_(None),
                Silencio.devia_avisar.is_(None),
            )
            .limit(_LOTE_SILENCIOS)
        ).all()
        if not ids:
            break
        total += session.execute(delete(Silencio).where(Silencio.id.in_(ids))).rowcount
        if len(ids) < _LOTE_SILENCIOS:
            break
    return total
