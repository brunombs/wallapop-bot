"""Saude e pendencias que o menu do painel mostra em toda pagina.

`resumo_do_menu(request)` e o global Jinja `menu(request)`: devolve o nivel de
saude (ponto da aba Sistema), as frases dos problemas e quantos alertas
enviados nos ultimos 7 dias ainda estao sem comentario (contagem da aba
Revisar). Reusa as leituras do Status (`dados_saude`) e `limites.estado_freio`,
sem duplicar regra. Cache de 15 s em `app.state`, para o menu nao pesar.
"""
from __future__ import annotations

import logging
import time
from datetime import timedelta

from fastapi import Request
from sqlalchemy import func, select

from app import limites
from app.api.dados_saude import _batida_mais_velha, _fila_status, _por_busca
from app.db import utcnow
from app.models import Notification
from app.worker import watchdog_stale

log = logging.getLogger(__name__)

CACHE_S = 15.0
DIAS_SEM_REVISAO = 7
BATIDA_PROBLEMA_S = 120
FILA_IA_ALERTA = 50
FILA_TELEGRAM_ALERTA = 10

# do menos grave para o mais grave; o nivel final e o pior dos sinais
_ORDEM = {"ok": 1, "atencao": 2, "problema": 3}

# trocado nos testes para controlar o relogio do cache
_relogio = time.monotonic


def _sem_revisao(session, agora) -> int:
    """Alertas enviados nos ultimos 7 dias sem comentario (= nao revisados).

    Uma COUNT so; `ix_notifications_status` ja corta por `status = 'sent'`.
    """
    corte = agora - timedelta(days=DIAS_SEM_REVISAO)
    return int(session.execute(
        select(func.count()).select_from(Notification)
        .where(Notification.status == "sent",
               Notification.comentario.is_(None),
               Notification.sent_at >= corte)).scalar() or 0)


def _calcular(request: Request) -> dict:
    app = request.app
    agora = utcnow()
    problemas: list[str] = []
    pior = {"nivel": "ok"}

    def marcar(nivel: str, frase: str) -> None:
        problemas.append(frase)
        if _ORDEM[nivel] > _ORDEM[pior["nivel"]]:
            pior["nivel"] = nivel

    worker = app.state.worker
    _nome, batida = _batida_mais_velha(app)
    if batida is not None and watchdog_stale(batida, agora, BATIDA_PROBLEMA_S):
        marcar("problema", "um laço do bot parou de bater (mais de 2 min)")
    if worker is not None and not worker.is_alive():
        marcar("problema", "o worker não está vivo")

    with app.state.sf() as s:
        fila = _fila_status(s)
        freio = limites.estado_freio(s, agora)
        buscas = _por_busca(s, agora, {})
        sem_revisao = _sem_revisao(s, agora)
        incertos = int(s.execute(
            select(func.count()).select_from(Notification)
            .where(Notification.status == "delivery_unknown")).scalar() or 0)

    if freio["critico"]:
        marcar("problema", "freio automático em nível crítico")
    elif freio["ativo"]:
        marcar("atencao", "freio automático ativo")
    if fila["ia_pendentes"] > FILA_IA_ALERTA:
        marcar("atencao", f"fila de IA com {fila['ia_pendentes']} itens")
    if fila["tg_pendentes"] > FILA_TELEGRAM_ALERTA:
        marcar("atencao", f"fila do Telegram com {fila['tg_pendentes']} itens")
    if incertos > 0:
        marcar("atencao", f"{incertos} envio(s) com entrega incerta")
    bloqueadas = [b for b in buscas if b["ativa"] and b["bloqueada"]]
    if bloqueadas:
        marcar("atencao", f"{len(bloqueadas)} busca(s) bloqueada(s) pelo Wallapop")

    nivel = pior["nivel"]
    if nivel == "ok" and worker is None:
        nivel = "desconhecido"
    return {"nivel": nivel, "problemas": problemas, "sem_revisao": sem_revisao}


def invalidar_cache(request: Request) -> None:
    """Joga fora o cache de 15 s: o proximo menu le o banco (ex.: apos comentar)."""
    request.app.state.menu_cache = None


def resumo_do_menu(request: Request) -> dict:
    """Nivel de saude, problemas e `sem_revisao`, com cache de 15 s.

    Erro de banco vira nivel `desconhecido` (e log): a pagina abre normal.
    """
    estado = request.app.state
    guardado = getattr(estado, "menu_cache", None)
    agora = _relogio()
    if guardado is not None and agora - guardado[0] < CACHE_S:
        return guardado[1]
    try:
        resumo = _calcular(request)
    except Exception:
        log.exception("menu: nao consegui ler a saude")
        resumo = {"nivel": "desconhecido", "problemas": [], "sem_revisao": 0}
    estado.menu_cache = (agora, resumo)
    return resumo
