"""Leituras de saude que o Status e o menu dividem.

Moram aqui (e nao em rotas_status.py) para o menu poder usa-las sem ciclo:
comum.py registra o menu, e rotas_status.py importa comum.py.
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import func, select

from app import limites
from app.models import Analysis, Notification, Search


def _batida_mais_velha(app) -> tuple[str | None, datetime | None]:
    """O laco com a batida mais antiga (worker ou IA) e quando ela foi.

    Com dois lacos (onda 9), olhar so o worker deixava a IA travada com o
    painel dizendo "saudavel".
    """
    lacos = [("worker", app.state.worker), ("ia", getattr(app.state, "laco_ia", None))]
    batidas = [
        (nome, getattr(laco, "last_loop_at", None) if nome == "worker" else laco.last_beat_at)
        for nome, laco in lacos
        if laco is not None
    ]
    batidas = [(nome, quando) for nome, quando in batidas if quando is not None]
    if not batidas:
        return None, None
    return min(batidas, key=lambda par: par[1])


def _por_busca(session, agora: datetime, vazias: dict[int, int]) -> list[dict]:
    """Uma linha por busca viva: agenda, bloqueio (T1.17) e o total remoto
    (`Search.total_remoto`, o oraculo de `cursor.remaining_documents`)."""
    searches = (
        session.execute(
            select(Search).where(Search.archived.is_(False)).order_by(Search.created_at)
        )
        .scalars()
        .all()
    )
    return [
        {
            "id": search.id,
            "nome": search.name,
            "ativa": search.active,
            "ultima_incremental": search.last_incremental_at,
            "ultima_completa": search.full_sweep_done_at,
            "bloqueada": limites.busca_bloqueada(search, agora),
            "blocked_until": search.blocked_until,
            "block_level": search.block_level,
            "total_remoto": search.total_remoto,
            "retomada_parcial": search.full_sweep_cursor is not None,
            "vazias_seguidas": vazias.get(search.id, 0),
        }
        for search in searches
    ]


def _fila_status(session) -> dict:
    """Backlog das duas filas persistidas, com a idade do item mais velho."""
    ia_pendentes = session.execute(
        select(func.count()).select_from(Analysis).where(Analysis.status == "pending")
    ).scalar()
    ia_mais_velha = session.execute(
        select(func.min(Analysis.created_at)).where(Analysis.status == "pending")
    ).scalar()
    tg_pendentes = session.execute(
        select(func.count()).select_from(Notification).where(Notification.status == "pending")
    ).scalar()
    tg_mais_velha = session.execute(
        select(func.min(Notification.created_at)).where(Notification.status == "pending")
    ).scalar()
    return {
        "ia_pendentes": ia_pendentes,
        "ia_mais_velha": ia_mais_velha,
        "tg_pendentes": tg_pendentes,
        "tg_mais_velha": tg_mais_velha,
    }
