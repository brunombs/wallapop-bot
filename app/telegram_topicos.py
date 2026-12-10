"""Administracao de topicos do forum: criar, arquivar, apagar.

Separado de `app.telegram` de proposito: enviar mensagem e administrar o grupo
sao responsabilidades diferentes, com consumidores diferentes — quem chama isto
e o PAINEL (cadastro e arquivamento de busca), nunca o remetente.

Toda funcao daqui devolve valor em vez de levantar. Elas rodam no caminho do
cadastro de uma busca, e o cadastro nao pode cair porque o bot perdeu o direito
de gerenciar topicos ou porque a rede oscilou: a busca nasce sem topico e fala
na raiz do grupo, que e visivel e conserta-se com um clique.
"""
from __future__ import annotations

import logging
import re

import httpx

from app.telegram import _api

log = logging.getLogger(__name__)

# Limite do `name` de createForumTopic na Bot API.
LIMITE_DO_NOME = 128

# Emoji, simbolos e os modificadores que os acompanham (seletor de variacao,
# ZWJ das sequencias compostas). NAO ponha emoji no NOME do topico: o Telegram
# desenha um icone PROPRIO ao lado dele, e o emoji no texto fica duplicado.
_EMOJI = re.compile(
    "[\U0001F000-\U0001FAFF\U00002600-\U000027BF\U00002B00-\U00002BFF"
    "\U00002190-\U000021FF\U00002300-\U000023FF\uFE0F\u200D]"
)


def _chamar(token: str, metodo: str, payload: dict, http) -> dict:
    """Uma chamada ao Telegram que NUNCA levanta.

    `_api` protege so a decodificacao do JSON: um `http.post` que estoura por
    rede fora, DNS ou timeout sobe a excecao inteira. Aqui a promessa e do
    MODULO, e nao dos chamadores \u2014 estas funcoes rodam no caminho do cadastro
    de uma busca, e um cadastro nao pode cair porque a rede oscilou. Deixar a
    protecao com quem chama e apostar que os tres call sites vao lembrar.
    """
    try:
        return _api(http, token, metodo, payload)
    except Exception:
        log.warning("Telegram %s falhou (rede?)", metodo, exc_info=True)
        return {"ok": False, "description": "falha de rede"}


def limpar_nome(nome: str) -> str:
    """O nome da busca virando nome de topico: sem emoji e dentro do limite.

    Cortar em 128 e melhor do que ver o cadastro falhar por causa de um apelido
    comprido — o topico com nome truncado ainda serve, o cadastro perdido nao.
    """
    limpo = _EMOJI.sub("", nome or "")
    return re.sub(r"\s{2,}", " ", limpo).strip()[:LIMITE_DO_NOME]


def chat_e_forum(token: str, chat_id: str, http=None) -> bool:
    """Este chat esta em modo forum?

    E o que decide se vale a pena criar topico ao cadastrar uma busca.
    Perguntar antes evita tentar `createForumTopic` em grupo comum — que nao
    quebra nada, mas poe um erro no log a cada cadastro, e log com erro
    rotineiro e log que ninguem le.
    """
    if not (token and chat_id):
        return False
    http = http or httpx.Client(timeout=30)
    data = _chamar(token, "getChat", {"chat_id": chat_id}, http)
    if not data.get("ok"):
        log.warning("getChat recusado para %s: %s", chat_id,
                    data.get("description"))
        return False
    resultado = data.get("result")
    if not isinstance(resultado, dict):
        return False
    return bool(resultado.get("is_forum"))


def criar_topico(token: str, chat_id: str, nome: str, http=None) -> int | None:
    """Cria um topico no forum e devolve o `message_thread_id` dele.

    Exige que o bot seja administrador com o direito de gerenciar topicos; sem
    isso o Telegram responde 400 "not enough rights" e o retorno e None.

    Sem `icon_custom_emoji_id` (decisao de 15/08/2026): o Telegram sorteia uma
    das 6 cores por topico, e as cores ja distinguem bem. O caminho do icone,
    se um dia for desejado, e pegar um id em `getForumTopicIconStickers`.
    """
    limpo = limpar_nome(nome)
    if not (token and chat_id and limpo):
        return None
    http = http or httpx.Client(timeout=30)
    data = _chamar(token, "createForumTopic",
                   {"chat_id": chat_id, "name": limpo}, http)
    if not data.get("ok"):
        log.warning("createForumTopic recusado em %s (%r): %s", chat_id, limpo,
                    data.get("description"))
        return None
    resultado = data.get("result")
    if not isinstance(resultado, dict):
        return None
    topico = resultado.get("message_thread_id")
    if topico:
        log.info("Topico %s criado no chat %s: %r", topico, chat_id, limpo)
    return topico


def fechar_topico(token: str, chat_id: str, topic_id: int,
                  apagar: bool = False, http=None) -> bool:
    """Arquiva o topico — ou o APAGA, quando quem chamou pediu isso.

    O padrao e fechar, e o padrao e a decisao: `deleteForumTopic` destroi o
    historico junto, e o historico de alertas e a prova de "o bot me avisou
    deste anuncio, nesta hora, por este preco". Fechado, o topico some da lista
    ativa, para de aceitar mensagens e reabre com um clique; apagado, nao volta.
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
    data = _chamar(token, metodo,
                   {"chat_id": chat_id, "message_thread_id": thread}, http)
    if not data.get("ok"):
        log.warning("%s recusado em %s/%s: %s", metodo, chat_id, topic_id,
                    data.get("description"))
        return False
    log.info("Topico %s %s no chat %s", topic_id,
             "apagado" if apagar else "fechado", chat_id)
    return True


# Resultados de `reabrir_topico`. Tres, e nao um booleano: "o topico nao existe
# mais" (o dono o apagou) pede uma acao diferente de "o Telegram nao respondeu".
REABERTO = "reaberto"
INEXISTENTE = "inexistente"
FALHOU = "falhou"

# Trechos (minusculos) que o Telegram usa quando o topico nao existe mais.
_SUMIU = ("thread not found", "topic_id_invalid", "topic_deleted",
          "topic not found")


def reabrir_topico(token: str, chat_id: str, topic_id: int,
                   http=None) -> str:
    """Reabre um topico fechado: REABERTO, INEXISTENTE ou FALHOU.

    Par de `fechar_topico` (modo padrao, que so fecha). Quem restaura uma busca
    arquivada chama isto; o topico apagado nao volta, e o chamador decide o que
    fazer com o INEXISTENTE. Topico que ja estava aberto (TOPIC_NOT_MODIFIED)
    conta como reaberto: o estado que se queria ja e o estado real.
    """
    if not (token and chat_id and topic_id):
        return FALHOU
    try:
        thread = int(topic_id)
    except (TypeError, ValueError):
        log.warning("Topico invalido para reabrir: %r", topic_id)
        return FALHOU
    http = http or httpx.Client(timeout=30)
    data = _chamar(token, "reopenForumTopic",
                   {"chat_id": chat_id, "message_thread_id": thread}, http)
    if data.get("ok"):
        log.info("Topico %s reaberto no chat %s", topic_id, chat_id)
        return REABERTO
    motivo = str(data.get("description") or "").lower()
    log.warning("reopenForumTopic recusado em %s/%s: %s", chat_id, topic_id,
                motivo)
    if "not_modified" in motivo:
        return REABERTO
    if any(trecho in motivo for trecho in _SUMIU):
        return INEXISTENTE
    return FALHOU
