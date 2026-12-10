"""Silencio: anuncio na faixa do teto que NAO alertou, e por que.

O dono revisa (aba Calados) o que o portao calou perto do que ele paga. So a
faixa de preco que interessa deixa rastro; o resto do acervo nao grava nada.

Este modulo e folha: importa so models, db, sqlalchemy e `app.ai.portao`
(puro). NUNCA importar `app.telegram` nem `app.ai.analyze` (eles importam
este modulo).
"""

from __future__ import annotations

from datetime import timedelta

from sqlalchemy import and_, delete, or_
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from app.ai.portao import teto_e_margem
from app.db import utcnow
from app.models import Silencio

MOTIVO_SEM_ENVIO = "anuncio sem envio e a busca exige"
MOTIVO_SENSOR = "busca sensor"
MOTIVO_ANTES_DA_BASELINE = "acervo anterior a baseline"
MOTIVO_DESCARTADO_NA_MAO = "descartado no painel"
MOTIVO_RESERVADO = "anuncio reservado"
MOTIVO_SUMIU = "anuncio fora do ar"
MOTIVO_VENDEDOR_SUSPEITO = "vendedor suspeito (conta nova)"
MOTIVO_CONTA_APAGADA = "conta do vendedor apagada"
MOTIVO_SEM_DESTINO = "busca sem chat de destino"
MOTIVO_JA_NA_FILA = "alerta ja na fila"
MOTIVO_MESMO_PRECO = "ja avisado neste preco"

# Estado de passagem ou decisao do proprio dono: nao e silencio a revisar.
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
    """Preco ate o teto mais a margem (com o teto reduzido da traseira)."""
    if search.teto_eur is None or not listing.price or listing.price <= 0:
        return False
    teto, margem = teto_e_margem(search, listing, analysis)
    if teto is None:
        return False
    return listing.price <= teto * (1 + margem / 100)


def registrar_silencio(session, listing, search, analysis, motivo) -> bool:
    """Upsert do par. Sem commit (quem chama commita). Devolve se gravou."""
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
        # So reescreve se mudou algo, e NUNCA a linha que o dono ja marcou.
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


def apagar_silencios_velhos(session, agora=None) -> int:
    """Sem comentario nem marca e mais velho que DIAS_DO_SILENCIO. Sem commit."""
    agora = agora or utcnow()
    corte = agora - timedelta(days=DIAS_DO_SILENCIO)
    return session.execute(
        delete(Silencio).where(
            Silencio.atualizado_em < corte,
            Silencio.comentario.is_(None),
            Silencio.devia_avisar.is_(None),
        )
    ).rowcount
