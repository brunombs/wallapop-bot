"""Forum topics: opening one per search, and deciding which may be closed."""

from __future__ import annotations

import logging

from fastapi import APIRouter, Form, Request
from sqlalchemy import select

from app.api.comum import _redirect, _sf
from app.i18n import _
from app.models import Search
from app.settings_store import get_setting, set_setting
from app.telegram import _topico_de_setting, resolve_route
from app.telegram_topicos import (
    chat_e_forum,
    criar_topico,
)

router = APIRouter()
log = logging.getLogger(__name__)


def _abrir_topico_da_busca(sf, search_id: int) -> int | None:
    """Create the forum topic for this search, when possible.

    Only the network calls are guarded: on failure the search keeps posting
    to the group root. A database error while saving the topic still raises.
    The session is closed before calling Telegram so no lock is held during
    the network call.
    """
    with sf() as s:
        search = s.get(Search, search_id)
        # Not a truthiness check: None means "not chosen" (create a topic),
        # 0 means "group root" on purpose (leave it), N is an existing topic.
        if search is None or search.telegram_topic_id is not None:
            return None
        # Sensor searches never notify, so a topic would stay empty.
        if not search.notify_enabled:
            return None
        token = get_setting(s, "telegram_token")
        chat, _topico = resolve_route(s, search)
        nome = search.name
    if not (token and chat):
        return None
    try:
        if not chat_e_forum(token, chat):
            return None
        topico = criar_topico(token, chat, nome)
    except Exception:
        log.exception("Falha ao abrir o topico da busca %s", search_id)
        return None
    if not topico:
        return None
    with sf() as s:
        search = s.get(Search, search_id)
        # `is None` again: the root (0) may have been chosen meanwhile.
        if search is not None and search.telegram_topic_id is None:
            search.telegram_topic_id = topico
            s.commit()
    return topico


@router.post("/searches/{search_id}/topico")
def criar_topico_da_busca(request: Request, search_id: int):
    sf = _sf(request)
    # Read only to pick the message for sensors; the real guard is in
    # `_abrir_topico_da_busca`.
    with sf() as s:
        search = s.get(Search, search_id)
        if search is not None and not search.notify_enabled:
            msg = _("Busca que so coleta precos nao avisa, entao nao ganha topico.")
            return _redirect("/searches", msg)
    topico = _abrir_topico_da_busca(sf, search_id)
    if topico:
        return _redirect("/searches", _("Topico %(topico)s criado no forum.", topico=topico))
    msg = _(
        "Nao deu para criar o topico: confira se o chat e um "
        "forum, se o token esta salvo e se o bot e administrador "
        "com o direito de gerenciar topicos."
    )
    return _redirect("/searches", msg, erro=True)


def _topico_a_fechar(session, search: Search) -> tuple[str, int] | None:
    """The (chat, topic) that archiving this search may close, or None.

    Must run before archiving. Never closes the global topic, the ops topics,
    or a topic shared with another live search. Topics are compared as
    (chat, topic) pairs because thread ids are only unique per group.
    """
    # Fast path only; the check below is what actually guards it.
    if not search.telegram_topic_id:
        return None
    chat, topico = resolve_route(session, search)
    if not (chat and topico):
        return None
    reservados = [
        (
            get_setting(session, "telegram_chat_id"),
            _topico_de_setting(session, "telegram_topic_id"),
        ),
        (get_setting(session, "error_chat_id"), _topico_de_setting(session, "error_topic_id")),
        (get_setting(session, "error_chat_id"), _topico_de_setting(session, "rotina_topic_id")),
    ]
    if any(str(chat) == str(c) and topico == t for c, t in reservados if t):
        return None
    outras = (
        session.execute(
            select(Search).where(
                Search.id != search.id,
                Search.archived.is_(False),
                Search.telegram_topic_id == topico,
            )
        )
        .scalars()
        .all()
    )
    for outra in outras:
        chat_da_outra, _topico = resolve_route(session, outra)
        if str(chat_da_outra) == str(chat):
            return None
    return str(chat), int(topico)


@router.post("/system/telegram/topico")
def criar_topico_de_ops(request: Request, qual: str = Form(...)):
    """Create the alarms or routine topic in the ops chat.

    `qual` is "error_topic_id" or "rotina_topic_id".
    """
    nomes = {"error_topic_id": _("Alarmes"), "rotina_topic_id": _("Rotina")}
    if qual not in nomes:
        return _redirect("/system", _("Topico desconhecido."))
    with _sf(request)() as s:
        token = get_setting(s, "telegram_token")
        chat = get_setting(s, "error_chat_id")
    if not (token and chat):
        return _redirect("/system", _("Configure token e chat de ops antes."))
    try:
        if not chat_e_forum(token, chat):
            return _redirect("/system", _("O chat de ops nao esta em modo forum."))
        topico = criar_topico(token, chat, nomes[qual])
    except Exception:
        log.exception("Falha ao criar o topico de ops %s", qual)
        topico = None
    if not topico:
        return _redirect("/system", _("Nao deu para criar o topico (veja o log)."), erro=True)
    with _sf(request)() as s:
        set_setting(s, qual, str(topico))
        s.commit()
    msg = _("Topico '%(nome)s' criado (%(topico)s).", nome=nomes[qual], topico=topico)
    return _redirect("/system", msg)
