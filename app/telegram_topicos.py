"""Forum topic management (create, close, delete, reopen), used by the web panel.

Every function returns a value instead of raising: these run while a search is
being saved, and that must not fail because the bot lacks rights or the network
blipped. The search then simply posts to the group root.
"""

from __future__ import annotations

import logging
import re

import httpx

from app.telegram import _api

log = logging.getLogger(__name__)

# Max length of `name` in createForumTopic.
LIMITE_DO_NOME = 128

# Telegram draws its own topic icon, so an emoji in the name shows up twice.
_EMOJI = re.compile(
    "[\U0001f000-\U0001faff\U00002600-\U000027bf\U00002b00-\U00002bff"
    "\U00002190-\U000021ff\U00002300-\U000023ff\ufe0f\u200d]"
)


def _chamar(token: str, metodo: str, payload: dict, http) -> dict:
    """Call the Bot API without ever raising (`_api` only guards JSON decoding)."""
    try:
        if http is not None:
            return _api(http, token, metodo, payload)
        with httpx.Client(timeout=30) as client:
            return _api(client, token, metodo, payload)
    except Exception as exc:
        # Log type only: httpx exceptions may include the request URL with the token.
        log.warning("Telegram %s falhou (%s)", metodo, type(exc).__name__)
        return {"ok": False, "description": "falha de rede"}


def limpar_nome(nome: str) -> str:
    """Turn a search name into a topic name: no emoji, truncated to the limit."""
    limpo = _EMOJI.sub("", nome or "")
    return re.sub(r"\s{2,}", " ", limpo).strip()[:LIMITE_DO_NOME]


def chat_e_forum(token: str, chat_id: str, http=None) -> bool:
    """True if the chat is a forum. Checked first to avoid a routine error log."""
    if not (token and chat_id):
        return False
    data = _chamar(token, "getChat", {"chat_id": chat_id}, http)
    if not data.get("ok"):
        log.warning("getChat recusado para %s: %s", chat_id, data.get("description"))
        return False
    resultado = data.get("result")
    if not isinstance(resultado, dict):
        return False
    return bool(resultado.get("is_forum"))


def criar_topico(token: str, chat_id: str, nome: str, http=None) -> int | None:
    """Create a forum topic and return its `message_thread_id`, or None.

    The bot must be an admin allowed to manage topics.
    """
    limpo = limpar_nome(nome)
    if not (token and chat_id and limpo):
        return None
    http = http or httpx.Client(timeout=30)
    data = _chamar(token, "createForumTopic", {"chat_id": chat_id, "name": limpo}, http)
    if not data.get("ok"):
        log.warning(
            "createForumTopic recusado em %s (%r): %s", chat_id, limpo, data.get("description")
        )
        return None
    resultado = data.get("result")
    if not isinstance(resultado, dict):
        return None
    topico = resultado.get("message_thread_id")
    if topico:
        log.info("Topico %s criado no chat %s: %r", topico, chat_id, limpo)
    return topico


def fechar_topico(token: str, chat_id: str, topic_id: int, apagar: bool = False, http=None) -> bool:
    """Close the topic, or delete it when `apagar` is set.

    Closing is the default because deleting also destroys the alert history.
    """
    if not (token and chat_id and topic_id):
        return False
    try:
        thread = int(topic_id)
    except (TypeError, ValueError):
        log.warning("Topico invalido para encerrar: %r", topic_id)
        return False
    http = http or httpx.Client(timeout=30)
    metodo = "deleteForumTopic" if apagar else "closeForumTopic"
    data = _chamar(token, metodo, {"chat_id": chat_id, "message_thread_id": thread}, http)
    if not data.get("ok"):
        log.warning("%s recusado em %s/%s: %s", metodo, chat_id, topic_id, data.get("description"))
        return False
    log.info("Topico %s %s no chat %s", topic_id, "apagado" if apagar else "fechado", chat_id)
    return True


# A deleted topic needs a different action than a failed call, hence three results.
REABERTO = "reaberto"
INEXISTENTE = "inexistente"
FALHOU = "falhou"

_SUMIU = ("thread not found", "topic_id_invalid", "topic_deleted", "topic not found")


def reabrir_topico(token: str, chat_id: str, topic_id: int, http=None) -> str:
    """Reopen a closed topic: REABERTO, INEXISTENTE or FALHOU.

    An already open topic (TOPIC_NOT_MODIFIED) counts as reopened.
    """
    if not (token and chat_id and topic_id):
        return FALHOU
    try:
        thread = int(topic_id)
    except (TypeError, ValueError):
        log.warning("Topico invalido para reabrir: %r", topic_id)
        return FALHOU
    http = http or httpx.Client(timeout=30)
    data = _chamar(
        token, "reopenForumTopic", {"chat_id": chat_id, "message_thread_id": thread}, http
    )
    if data.get("ok"):
        log.info("Topico %s reaberto no chat %s", topic_id, chat_id)
        return REABERTO
    motivo = str(data.get("description") or "").lower()
    log.warning("reopenForumTopic recusado em %s/%s: %s", chat_id, topic_id, motivo)
    if "not_modified" in motivo:
        return REABERTO
    if any(trecho in motivo for trecho in _SUMIU):
        return INEXISTENTE
    return FALHOU
