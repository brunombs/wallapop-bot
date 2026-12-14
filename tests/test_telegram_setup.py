"""Chat detection used by the setup wizard, with a fake Bot API."""

import json

import httpx
import pytest

from app import telegram_setup
from app.settings_store import get_setting, set_setting
from app.telegram import CommandPoller

TOKEN = "123456:AAbbCC_dd-ee"


def api(respostas: dict) -> httpx.Client:
    """Client answering each Bot API method with the given (status, body)."""
    pedidos = []

    def tratar(request: httpx.Request) -> httpx.Response:
        metodo = request.url.path.rsplit("/", 1)[-1]
        pedidos.append((metodo, json.loads(request.content or b"{}")))
        status, corpo = respostas[metodo]
        return httpx.Response(status, json=corpo)

    cliente = httpx.Client(transport=httpx.MockTransport(tratar))
    cliente.pedidos = pedidos
    return cliente


def updates(*mensagens) -> dict:
    resultado = [{"update_id": i, "message": m} for i, m in enumerate(mensagens, 1)]
    return {"getUpdates": (200, {"ok": True, "result": resultado})}


def msg(chat_id, tipo, titulo="", **extra) -> dict:
    return {"text": "/start", "chat": {"id": chat_id, "type": tipo, "title": titulo}, **extra}


def test_detecta_grupo_e_supergrupo_sem_repetir_e_sem_conversa_privada(sf):
    http = api(
        updates(
            msg(-10, "group", "Ofertas"),
            msg(-100200, "supergroup", "Alertas"),
            msg(-10, "group", "Ofertas"),
            msg(55, "private"),
        )
    )
    with sf() as s:
        grupos = telegram_setup.detectar(s, TOKEN, http=http)
    assert [(g.chat_id, g.titulo) for g in grupos] == [("-10", "Ofertas"), ("-100200", "Alertas")]
    # No offset: detecting must not confirm (and lose) the pending updates.
    assert "offset" not in http.pedidos[0][1]


def test_grupo_onde_o_bot_foi_adicionado_conta(sf):
    chat = {"id": -100300, "type": "supergroup", "title": "Novo"}
    evento = {"chat": chat, "new_chat_member": {"status": "member"}}
    resposta = {"ok": True, "result": [{"update_id": 1, "my_chat_member": evento}]}
    with sf() as s:
        grupos = telegram_setup.detectar(s, TOKEN, http=api({"getUpdates": (200, resposta)}))
    assert [g.chat_id for g in grupos] == ["-100300"]


def test_grupo_que_virou_supergrupo_troca_de_id(sf):
    http = api(
        updates(
            msg(-10, "group", "Ofertas"),
            msg(-10, "group", "Ofertas", migrate_to_chat_id=-100999),
            msg(-100999, "supergroup", "Ofertas"),
        )
    )
    with sf() as s:
        grupos = telegram_setup.detectar(s, TOKEN, http=http)
    assert [g.chat_id for g in grupos] == ["-100999"]


def test_sem_mensagens_devolve_lista_vazia(sf):
    with sf() as s:
        assert telegram_setup.detectar(s, TOKEN, http=api(updates())) == []


@pytest.mark.parametrize("status", [401, 404])
def test_token_recusado(sf, status):
    recusa = {"ok": False, "error_code": status, "description": "Unauthorized"}
    with sf() as s, pytest.raises(telegram_setup.TokenInvalido):
        telegram_setup.detectar(s, TOKEN, http=api({"getUpdates": (status, recusa)}))


def test_token_fora_do_formato_nem_chega_a_rede(sf):
    http = api({})
    with sf() as s, pytest.raises(telegram_setup.TokenInvalido):
        telegram_setup.detectar(s, "abc/../x", http=http)
    assert http.pedidos == []


def test_conflito_com_o_poller_usa_o_que_ja_foi_visto(sf):
    conflito = {"ok": False, "error_code": 409, "description": "Conflict"}
    with sf() as s:
        telegram_setup.anotar_chats(s, [{"update_id": 1, "message": msg(-10, "group", "Ofertas")}])
        s.commit()
        grupos = telegram_setup.detectar(s, TOKEN, http=api({"getUpdates": (409, conflito)}))
    assert [g.chat_id for g in grupos] == ["-10"]


def test_falha_de_rede_nao_vaza_o_token(sf):
    def cair(request):
        raise httpx.ConnectError(f"sem rede: {request.url}")

    http = httpx.Client(transport=httpx.MockTransport(cair))
    with sf() as s, pytest.raises(telegram_setup.ErroTelegram) as erro:
        telegram_setup.detectar(s, TOKEN, http=http)
    assert TOKEN not in str(erro.value)


def test_nome_do_bot(sf):
    http = api({"getMe": (200, {"ok": True, "result": {"username": "meu_bot"}})})
    assert telegram_setup.nome_do_bot(TOKEN, http=http) == "meu_bot"


def test_poller_anota_os_grupos_que_consome(sf):
    """The poller confirms updates, so detection relies on what it recorded."""
    with sf() as s:
        set_setting(s, "telegram_token", TOKEN)
        s.commit()
    CommandPoller(sf, http=api(updates(msg(-10, "group", "Ofertas")))).step()
    with sf() as s:
        assert [g.chat_id for g in telegram_setup.grupos_vistos(s)] == ["-10"]
        assert get_setting(s, "tg_offset") == "1"
