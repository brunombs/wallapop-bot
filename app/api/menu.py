"""Health level and review count shown in the panel menu on every page.

`resumo_do_menu` is exposed to Jinja as `menu(request)` and cached for 15 s
in `app.state`.
"""

from __future__ import annotations

import logging
import time
from datetime import timedelta

from fastapi import Request
from sqlalchemy import func, select

from app import assistente, limites
from app.api.dados_saude import _batida_mais_velha, _fila_status, _por_busca
from app.db import utcnow
from app.i18n import _, idioma_atual, lista
from app.models import Notification
from app.worker import watchdog_stale

log = logging.getLogger(__name__)

CACHE_S = 15.0
DIAS_SEM_REVISAO = 7
BATIDA_PROBLEMA_S = 120
FILA_IA_ALERTA = 50
FILA_TELEGRAM_ALERTA = 10

# The final level is the worst signal.
_ORDEM = {"ok": 1, "atencao": 2, "problema": 3}

# Replaced in tests to control the cache clock.
_relogio = time.monotonic


def _sem_revisao(session, agora) -> int:
    """Alerts sent in the last 7 days that have no comment yet."""
    corte = agora - timedelta(days=DIAS_SEM_REVISAO)
    return int(
        session.execute(
            select(func.count())
            .select_from(Notification)
            .where(
                Notification.status == "sent",
                Notification.comentario.is_(None),
                Notification.sent_at >= corte,
            )
        ).scalar()
        or 0
    )


def _sinais_dos_lacos(app, agora) -> list[tuple[str, str, str]]:
    """Problems of the threads, as (level, sentence, /system section anchor)."""
    sinais = []
    worker = app.state.worker
    _nome, batida = _batida_mais_velha(app)
    if batida is not None and watchdog_stale(batida, agora, BATIDA_PROBLEMA_S):
        sinais.append(("problema", _("um laço do bot parou de bater (mais de 2 min)"), "filas-ia"))
    if worker is not None and not worker.is_alive():
        sinais.append(("problema", _("o worker não está vivo"), "filas-ia"))
    return sinais


def _contar_incertos(session) -> int:
    return int(
        session.execute(
            select(func.count())
            .select_from(Notification)
            .where(Notification.status == "delivery_unknown")
        ).scalar()
        or 0
    )


def _sinais_do_banco(
    freio: dict, fila: dict, incertos: int, buscas: list[dict]
) -> list[tuple[str, str, str]]:
    """Problems read from the database, in the same shape."""
    sinais = []
    if freio["critico"]:
        sinais.append(("problema", _("freio automático em nível crítico"), "autofreio"))
    elif freio["ativo"]:
        sinais.append(("atencao", _("freio automático ativo"), "autofreio"))
    if fila["ia_pendentes"] > FILA_IA_ALERTA:
        sinais.append(
            ("atencao", _("fila de IA com %(n)s itens", n=fila["ia_pendentes"]), "filas-ia")
        )
    if fila["tg_pendentes"] > FILA_TELEGRAM_ALERTA:
        frase = _("fila do Telegram com %(n)s itens", n=fila["tg_pendentes"])
        sinais.append(("atencao", frase, "filas-ia"))
    if incertos > 0:
        frase = _("%(n)s envio(s) com entrega incerta", n=incertos)
        sinais.append(("atencao", frase, "envios-incertos"))
    bloqueadas = [b for b in buscas if b["ativa"] and b["bloqueada"]]
    if bloqueadas:
        frase = _("%(n)s busca(s) bloqueada(s) pelo Wallapop", n=len(bloqueadas))
        sinais.append(("atencao", frase, "buscas"))
    return sinais


def _calcular_com_dados(
    request: Request, *, fila=None, freio=None, buscas=None, incertos=None
) -> dict:
    app = request.app
    agora = utcnow()
    sinais = _sinais_dos_lacos(app, agora)
    with app.state.sf() as s:
        if fila is None:
            fila = _fila_status(s)
        if freio is None:
            freio = limites.estado_freio(s, agora)
        if buscas is None:
            buscas = _por_busca(s, agora, {})
        sem_revisao = _sem_revisao(s, agora) if app.state.cfg.revisao else 0
        if incertos is None:
            incertos = _contar_incertos(s)
        falta = assistente.faltando(s, app.state.cfg)
    sinais += _sinais_do_banco(freio, fila, incertos, buscas)
    if falta:
        partes = lista([rotulo for _passo, rotulo in falta])
        frase = _("configuração incompleta: falta %(partes)s", partes=partes)
        sinais.append(("atencao", frase, "configuracao"))

    nivel = max((n for n, _frase, _secao in sinais), key=_ORDEM.__getitem__, default="ok")
    if nivel == "ok" and app.state.worker is None:
        nivel = "desconhecido"
    return {
        "nivel": nivel,
        "problemas": [frase for _nivel, frase, _secao in sinais],
        "sem_revisao": sem_revisao,
        "detalhes": [{"frase": f, "secao": s, "nivel": n} for n, f, s in sinais],
    }


def _calcular(request: Request) -> dict:
    return _calcular_com_dados(request)


def saude_agora(request: Request, *, fila=None, freio=None, buscas=None, incertos=None) -> dict:
    """Same reading as the menu, without the cache."""
    try:
        return _calcular_com_dados(
            request, fila=fila, freio=freio, buscas=buscas, incertos=incertos
        )
    except Exception:
        log.exception("sistema: nao consegui ler a saude")
        return {"nivel": "desconhecido", "problemas": [], "sem_revisao": 0, "detalhes": []}


def invalidar_cache(request: Request) -> None:
    """Drop the menu cache so the next page reads the database."""
    request.app.state.menu_cache = None


def resumo_do_menu(request: Request) -> dict:
    """Cached health summary; a database error yields level `desconhecido`."""
    estado = request.app.state
    guardado = getattr(estado, "menu_cache", None)
    agora = _relogio()
    # The sentences are already translated, so the language is part of the key.
    idioma = idioma_atual()
    if guardado is not None and guardado[2] == idioma and agora - guardado[0] < CACHE_S:
        return guardado[1]
    try:
        resumo = _calcular(request)
    except Exception:
        log.exception("menu: nao consegui ler a saude")
        resumo = {"nivel": "desconhecido", "problemas": [], "sem_revisao": 0, "detalhes": []}
    estado.menu_cache = (agora, resumo, idioma)
    return resumo
