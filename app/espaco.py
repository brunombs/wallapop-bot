"""Disk usage of the bot and the limits on how much it may use.

Read by the worker (which decides what to delete, in `app/retencao.py`) and by
the panel. Reports measured values only, never projections.
"""

from __future__ import annotations

import logging
import time
from datetime import datetime, timedelta
from pathlib import Path

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.config import Config
from app.db import utcnow
from app.settings_store import get_setting, set_setting

log = logging.getLogger(__name__)

# `settings` keys holding when each routine last ran. Stored in the database
# so the cooldowns survive container restarts.
CHAVE_ULTIMA_PODA = "espaco_ultima_poda"
CHAVE_ULTIMA_RETENCAO = "espaco_ultima_retencao"
CHAVE_ULTIMA_PASSAGEM_TETO = "espaco_teto_ultima_passagem"
CHAVE_FAIXA_VIGENTE = "espaco_faixa_vigente"
CHAVE_AVISO_DO_PISO = "espaco_piso_bloqueou_aviso"

MB = 1024 * 1024

# Files SQLite keeps next to the database in WAL mode.
SUFIXOS = ("", "-wal", "-shm")


def piso_de_seguranca(cfg: Config) -> int:
    """Minimum age in days below which no listing is deleted.

    Never shorter than the price reference window used for the median.
    """
    return max(cfg.piso_retencao_dias, cfg.ref_window_days)


def prazo_de_retencao(cfg: Config) -> int:
    """Effective retention; a value set below the safety floor is ignored."""
    return max(cfg.retencao_dias, piso_de_seguranca(cfg))


def tamanho_do_banco(db_path: str) -> int:
    """Database size in bytes, including the `-wal` and `-shm` files.

    The WAL can grow by hundreds of MB during a purge, so it must be counted.
    Missing files count as zero.
    """
    total = 0
    for sufixo in SUFIXOS:
        try:
            total += Path(f"{db_path}{sufixo}").stat().st_size
        except OSError:
            continue
    return total


def tamanho_por_tabela(session: Session) -> list[dict]:
    """Size and row count per table, largest first, from `dbstat`.

    `dbstat` is an optional SQLite build feature; without it the list is empty.
    """
    try:
        linhas = session.execute(
            text("select name, sum(pgsize) as bytes from dbstat group by name")
        ).all()
    except Exception:  # pragma: no cover - depende da compilacao do SQLite
        log.warning("dbstat indisponivel neste SQLite, quebra por tabela vazia")
        session.rollback()
        return []
    tabelas = {
        t
        for t in session.execute(
            text("select name from sqlite_master where type='table' and name not like 'sqlite_%'")
        ).scalars()
    }
    saida = []
    for nome, quantos_bytes in linhas:
        if nome not in tabelas:
            continue  # indexes and internal schema
        citado = '"' + nome.replace('"', '""') + '"'
        total_linhas = session.execute(text(f"select count(*) from {citado}")).scalar() or 0
        saida.append(
            {"tabela": nome, "bytes": int(quantos_bytes or 0), "linhas": int(total_linhas)}
        )
    saida.sort(key=lambda t: t["bytes"], reverse=True)
    return saida


def carimbar(session: Session, chave: str) -> None:
    """Record that a routine just ran (ISO UTC). Does not commit."""
    set_setting(session, chave, utcnow().isoformat())


def lido_em(session: Session, chave: str) -> str | None:
    return get_setting(session, chave) or None


def em_repouso(session: Session, chave: str, horas: float) -> bool:
    """True if the routine for this key ran in the last `horas` hours.

    An unreadable timestamp counts as never run.
    """
    marca = lido_em(session, chave)
    if not marca:
        return False
    try:
        quando = datetime.fromisoformat(marca)
    except ValueError:
        return False
    return (utcnow() - quando) < timedelta(hours=horas)


def faixa(banco_bytes: int, cfg: Config) -> str:
    """'ok', 'atencao' or 'alerta'."""
    if banco_bytes >= cfg.teto_banco_mb * MB:
        return "alerta"
    if banco_bytes >= cfg.alerta_banco_mb * MB:
        return "atencao"
    return "ok"


# `dbstat` reads the whole file, so the per-table breakdown is cached.
TABELAS_TTL_S = 3600
_relogio = time.monotonic
_tabelas: dict[str, tuple[float, list[dict]]] = {}


def _tabelas_em_cache(session: Session, cfg: Config) -> list[dict]:
    agora = _relogio()
    guardado = _tabelas.get(cfg.db_path)
    if guardado is None or agora - guardado[0] > TABELAS_TTL_S:
        guardado = (agora, tamanho_por_tabela(session))
        _tabelas[cfg.db_path] = guardado
    return guardado[1]


def retrato(session: Session, cfg: Config) -> dict:
    """Disk usage snapshot for the panel, in raw bytes."""
    banco = tamanho_do_banco(cfg.db_path)
    teto = cfg.teto_banco_mb * MB
    return {
        "medido_em": utcnow().isoformat(),
        "banco_bytes": banco,
        "teto_bytes": teto,
        "alerta_bytes": cfg.alerta_banco_mb * MB,
        "falta_bytes": teto - banco,
        "faixa": faixa(banco, cfg),
        "tabelas": _tabelas_em_cache(session, cfg),
        "politica": {
            "retencao_dias": prazo_de_retencao(cfg),
            "poda_payload_dias": cfg.poda_payload_dias,
            "piso_dias": piso_de_seguranca(cfg),
        },
        "ultima_poda": lido_em(session, CHAVE_ULTIMA_PODA),
        "ultima_retencao": lido_em(session, CHAVE_ULTIMA_RETENCAO),
        "ultima_passagem_do_teto": lido_em(session, CHAVE_ULTIMA_PASSAGEM_TETO),
    }
