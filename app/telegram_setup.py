"""Find the group for the alerts while setting up the bot."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass

import httpx
from sqlalchemy.orm import Session

from app.i18n import _
from app.settings_store import get_setting, set_setting

API = "https://api.telegram.org/bot{token}/{method}"
CHAVE_GRUPOS = "tg_chats_vistos"
TIPOS_DE_GRUPO = ("group", "supergroup")
# The token goes into the URL path, so anything else is refused before that.
_FORMATO_DO_TOKEN = re.compile(r"\d+:[\w-]+", re.ASCII)


class ErroTelegram(Exception):
    """The Bot API could not answer. The message never carries the token."""


class TokenInvalido(ErroTelegram):
    def __init__(self):
        super().__init__(_("o Telegram recusou o token; confira o que o @BotFather mandou"))


@dataclass(frozen=True)
class Grupo:
    chat_id: str
    titulo: str


def formato_de_token(token: str) -> bool:
    return bool(_FORMATO_DO_TOKEN.fullmatch(token))


def _chamar(token: str, metodo: str, payload: dict, http: httpx.Client | None):
    if not formato_de_token(token):
        raise TokenInvalido
    http = http or httpx.Client(timeout=20)
    try:
        resposta = http.post(API.format(token=token, method=metodo), json=payload)
        dados = resposta.json()
    except (httpx.HTTPError, ValueError):
        # `from None`: the httpx message includes the URL, and so the token.
        raise ErroTelegram(_("não consegui falar com o Telegram; tente de novo")) from None
    if dados.get("ok"):
        return dados.get("result")
    if dados.get("error_code") in (401, 404):
        raise TokenInvalido
    raise ErroTelegram(str(dados.get("description") or _("o Telegram recusou o pedido")))


def nome_do_bot(token: str, http: httpx.Client | None = None) -> str:
    return _chamar(token, "getMe", {}, http).get("username") or _("sem nome")


def _guardados(session: Session) -> dict[str, str]:
    try:
        return json.loads(get_setting(session, CHAVE_GRUPOS) or "{}")
    except ValueError:
        return {}


def anotar_chats(session: Session, updates: list[dict]) -> None:
    """Record the groups present in these updates, without committing.

    Also called by the command poller, whose reading confirms the updates and
    removes them from Telegram's queue.
    """
    grupos = _guardados(session)
    antes = dict(grupos)
    for update in updates:
        evento = update.get("message") or update.get("my_chat_member") or {}
        chat = evento.get("chat") or {}
        chat_id = str(chat.get("id") or "")
        saiu = (evento.get("new_chat_member") or {}).get("status") in ("left", "kicked")
        # A group upgraded to supergroup gets a new id; the old one stops working.
        if saiu or evento.get("migrate_to_chat_id"):
            grupos.pop(chat_id, None)
        elif chat_id and chat.get("type") in TIPOS_DE_GRUPO:
            grupos[chat_id] = chat.get("title") or chat_id
    if grupos != antes:
        set_setting(session, CHAVE_GRUPOS, json.dumps(grupos, ensure_ascii=False))


def grupos_vistos(session: Session) -> list[Grupo]:
    return [Grupo(chat_id, titulo) for chat_id, titulo in _guardados(session).items()]


def esquecer_grupos(session: Session) -> None:
    """Drop what was recorded for another bot, without committing."""
    set_setting(session, CHAVE_GRUPOS, "")


def detectar(session: Session, token: str, http: httpx.Client | None = None) -> list[Grupo]:
    """Groups where the bot has seen activity. Commits what it finds."""
    pedido = {"timeout": 0, "allowed_updates": ["message", "my_chat_member"]}
    try:
        updates = _chamar(token, "getUpdates", pedido, http)
    except TokenInvalido:
        raise
    except ErroTelegram:
        # Typically a conflict with the poller, which records the groups itself.
        if vistos := grupos_vistos(session):
            return vistos
        raise
    anotar_chats(session, updates or [])
    session.commit()
    return grupos_vistos(session)
