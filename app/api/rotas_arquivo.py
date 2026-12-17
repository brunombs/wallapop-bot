"""Archiving, restoring and permanently deleting searches."""

from __future__ import annotations

import logging

from fastapi import APIRouter, Form, Request
from sqlalchemy import select, update

from app.apagar_busca import apagar_busca, ids_da_familia
from app.api.comum import _redirect, _sf
from app.api.rotas_topicos import _abrir_topico_da_busca, _topico_a_fechar
from app.db import devolver_paginas
from app.i18n import _
from app.models import Notification, Search
from app.settings_store import get_setting
from app.telegram import resolve_route
from app.telegram_topicos import (
    INEXISTENTE,
    REABERTO,
    fechar_topico,
    reabrir_topico,
)

router = APIRouter()
log = logging.getLogger(__name__)


BUSCA_ARQUIVADA_ERRO = "busca arquivada"


def _recado_do_topico(encerrado: bool, havia_alvo: bool, opcao: str) -> str:
    if encerrado:
        return " " + (
            _("Topico apagado.") if opcao == "apagar" else _("Topico arquivado no forum.")
        )
    if havia_alvo:
        return " " + _("O topico nao pode ser encerrado (veja o log).")
    return ""


@router.post("/searches/{search_id}/archive")
def archive_search(request: Request, search_id: int, topico: str = Form("arquivar")):
    """Archive the search and handle its topic.

    `topico` is "manter", "arquivar" (default) or "apagar". "apagar" only
    changes how the topic is closed; `_topico_a_fechar` still decides whether.
    """
    with _sf(request)() as s:
        search = s.get(Search, search_id)
        if search is None:
            return _redirect("/searches", _("Busca nao encontrada."))
        alvo = _topico_a_fechar(s, search) if topico != "manter" else None
        token = get_setting(s, "telegram_token")
        search.archived = True
        search.active = False
        # Drop pending alerts, or they would fail against the closed topic.
        canceladas = s.execute(
            update(Notification)
            .where(Notification.search_id == search_id, Notification.status == "pending")
            .values(status="failed", error=BUSCA_ARQUIVADA_ERRO)
        ).rowcount
        s.commit()
    # After commit: no network calls inside an open transaction.
    encerrado = False
    if alvo and token:
        try:
            encerrado = fechar_topico(token, alvo[0], alvo[1], apagar=(topico == "apagar"))
        except Exception:
            log.exception("Falha ao encerrar o topico %s", alvo)
    recado = _("Busca arquivada (%(n)s alertas pendentes cancelados).", n=canceladas)
    recado += _recado_do_topico(encerrado, bool(alvo), topico)
    return _redirect("/searches", recado)


def _recusa_do_restauro(session, search: Search) -> str | None:
    """A family alerts each listing once, so it keeps at most one live local search."""
    if search.origem_id is None:
        return None
    origem = session.get(Search, search.origem_id)
    if origem is None or origem.archived:
        return _(
            'Nao deu para restaurar "%(nome)s": a busca de '
            "origem esta arquivada. Restaure a origem primeiro.",
            nome=search.name,
        )
    outra = (
        session.execute(
            select(Search.id).where(
                Search.origem_id == search.origem_id,
                Search.archived.is_(False),
                Search.id != search.id,
            )
        )
        .scalars()
        .first()
    )
    if outra is not None:
        return _(
            'Nao deu para restaurar "%(nome)s": a origem ja tem outra busca perto de mim.',
            nome=search.name,
        )
    return None


def _recriar_topico_apagado(request: Request, search_id: int, topico: int) -> str:
    """Replace a topic Telegram no longer has; returns the message suffix."""
    with _sf(request)() as s:
        busca = s.get(Search, search_id)
        # Only clear it if the topic was not changed meanwhile.
        if busca is not None and busca.telegram_topic_id == topico:
            busca.telegram_topic_id = None
            s.commit()
    # Recreate only because the topic was just confirmed missing.
    try:
        novo = _abrir_topico_da_busca(_sf(request), search_id)
    except Exception:
        log.exception("Falha ao recriar o topico da busca %s", search_id)
        novo = None
    if novo:
        return " " + _("O topico tinha sido apagado no Telegram; um novo foi criado.")
    return " " + _(
        "O topico tinha sido apagado no Telegram; crie um novo em Avancado > Criar topico."
    )


def _reabrir_topico_restaurado(
    request: Request, search_id: int, token: str, chat: str, topico: int
) -> str:
    """Try to reopen the topic of a restored search; returns the message suffix."""
    try:
        resultado = reabrir_topico(token, str(chat), int(topico))
    except Exception:
        log.exception("Falha ao reabrir o topico %s", topico)
        resultado = None
    if resultado == REABERTO:
        return " " + _("Topico reaberto.")
    if resultado == INEXISTENTE:
        return _recriar_topico_apagado(request, search_id, topico)
    return " " + _(
        "Nao deu para reabrir o topico no Telegram (veja o log); a busca voltou assim mesmo."
    )


@router.post("/searches/{search_id}/restaurar")
def restaurar_search(request: Request, search_id: int):
    """Restore an archived search as paused and try to reopen its topic.

    If Telegram says the topic no longer exists, the id is cleared so a new
    one is created when the search resumes.
    """
    topico = chat = token = None
    with _sf(request)() as s:
        search = s.get(Search, search_id)
        if search is None or not search.archived:
            return _redirect("/searches", _("Busca arquivada nao encontrada."))
        recusa = _recusa_do_restauro(s, search)
        if recusa:
            return _redirect("/searches", recusa, erro=True)
        search.archived = False
        search.active = False
        nome = search.name
        if search.telegram_topic_id:
            topico = search.telegram_topic_id
            token = get_setting(s, "telegram_token")
            chat, _topico = resolve_route(s, search)
        s.commit()
    recado = _('Busca "%(nome)s" restaurada, pausada.', nome=nome)
    if topico and token and chat:
        # After commit: no network calls inside an open transaction.
        recado += _reabrir_topico_restaurado(request, search_id, token, chat, topico)
    return _redirect("/searches", recado)


def _encerrar_topicos(alvos: set[tuple[str, int]], token: str, apagar: bool) -> int:
    """Close or delete each topic; returns how many succeeded."""
    if not token:
        return 0
    encerrados = 0
    for chat, top in sorted(alvos):
        try:
            encerrados += bool(fechar_topico(token, chat, top, apagar=apagar))
        except Exception:
            log.exception("Falha ao encerrar o topico %s", (chat, top))
    return encerrados


@router.post("/searches/{search_id}/apagar")
def apagar_search(request: Request, search_id: int, topico: str = Form("apagar")):
    """Permanently delete the search and the data only it uses.

    The topic follows the `_topico_a_fechar` guards and defaults to "apagar".
    """
    with _sf(request)() as s:
        if s.get(Search, search_id) is None:
            return _redirect("/searches", _("Busca nao encontrada."))
        familia = ids_da_familia(s, search_id)
        # Archive the family first so a sibling in the same topic does not
        # count as another live search.
        buscas = [s.get(Search, i) for i in familia]
        for b in buscas:
            b.archived = True
            b.active = False
        s.flush()
        alvos = set()
        if topico != "manter":
            alvos = {alvo for b in buscas if (alvo := _topico_a_fechar(s, b))}
        token = get_setting(s, "telegram_token")
        nome = buscas[0].name
        r = apagar_busca(s, search_id)
        devolver_paginas(s)
    # After commit: no network calls inside an open transaction.
    encerrados = _encerrar_topicos(alvos, token, apagar=(topico == "apagar"))
    apagada = (
        _('Busca "%(nome)s" apagada (com %(n)s busca perto de mim)', nome=nome, n=r.buscas - 1)
        if r.buscas > 1
        else _('Busca "%(nome)s" apagada', nome=nome)
    )
    recado = _(
        "%(apagada)s: %(anuncios)s anuncios, %(analises)s analises, "
        "%(avisos)s avisos e %(vendedores)s vendedores removidos.",
        apagada=apagada,
        anuncios=r.anuncios,
        analises=r.analises,
        avisos=r.avisos,
        vendedores=r.vendedores,
    )
    recado += _recado_do_topico(bool(encerrados), bool(alvos), topico)
    return _redirect("/searches", recado)
