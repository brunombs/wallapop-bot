"""Secrets are write only in the panel: never sent back to the browser."""

import pytest

from app.settings_store import get_setting, set_setting, set_settings

GEMINI = "AIzaSy-chave-muito-secreta-9xYz"
TOKEN = "123456:token-muito-secreto-a1B2"
PAGINAS = [
    "/system",
    "/system/secao/banco?fragmento=1",
    "/system/secao/perfis",
    "/system/secao/silencio",
    "/searches",
    "/listings",
    "/enviados",
    "/calados",
]


def _gravar(app):
    with app.state.sf() as s:
        set_settings(s, {"gemini_api_key": GEMINI})
        set_setting(s, "telegram_token", TOKEN)
        s.commit()


@pytest.mark.parametrize("rota", PAGINAS)
def test_segredo_salvo_no_painel_nunca_aparece_no_html(web, rota):
    client, app = web
    _gravar(app)
    pagina = client.get(rota).text
    assert GEMINI not in pagina
    assert TOKEN not in pagina


def test_segredo_do_env_tambem_nao_aparece(web, monkeypatch):
    client, app = web
    from dataclasses import replace

    app.state.cfg = replace(app.state.cfg, gemini_api_key=GEMINI)
    assert GEMINI not in client.get("/system").text


def test_pagina_mostra_so_o_final(web):
    client, app = web
    _gravar(app)
    pagina = client.get("/system").text
    assert "…9xYz" in pagina
    assert "…a1B2" in pagina
    assert 'name="orig_gemini_api_key"' not in pagina
    assert 'name="orig_telegram_token"' not in pagina
    assert 'form="testar-ia"' in pagina
    assert 'form="testar-telegram"' in pagina


def test_segredo_curto_nao_mostra_nada(web):
    client, app = web
    with app.state.sf() as s:
        set_setting(s, "telegram_token", "curtinho")
        s.commit()
    pagina = client.get("/system").text
    assert "curtinho" not in pagina
    assert "…inho" not in pagina


def test_substituir_grava_o_novo_e_em_branco_mantem(web):
    client, app = web
    _gravar(app)
    client.post("/system/telegram", data={"telegram_token": "999:outro", "error_chat_id": ""})
    client.post("/system/ia", data={"gemini_api_key": ""})
    with app.state.sf() as s:
        assert get_setting(s, "telegram_token") == "999:outro"
        assert get_setting(s, "gemini_api_key") == GEMINI
