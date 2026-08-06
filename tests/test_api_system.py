import os
from pathlib import Path
from unittest import mock

from sqlalchemy import event

from app.ai.providers import AllProvidersExhausted, MalformedResponse
from app.settings_store import get_setting, set_setting, set_settings


def test_pagina_sistema_renderiza(web):
    client, _app = web
    page = client.get("/system")
    assert page.status_code == 200
    assert "Telegram" in page.text
    assert "Fila pendente" in page.text


def test_salvar_telegram_preserva_token_quando_em_branco(web):
    client, app = web
    client.post("/system/telegram", data={"telegram_token": "111:aaa",
                                          "error_chat_id": "-9"})
    client.post("/system/telegram", data={"telegram_token": "",
                                          "error_chat_id": "-8"})
    with app.state.sf() as s:
        assert get_setting(s, "telegram_token") == "111:aaa"
        assert get_setting(s, "error_chat_id") == "-8"


def test_botao_de_teste_usa_token_salvo(web):
    client, app = web
    calls = []
    app.state.send_test_fn = lambda token, chat: (calls.append((token, chat))
                                                  or (True, "ok"))
    with app.state.sf() as s:
        set_setting(s, "telegram_token", "tok")
        set_setting(s, "error_chat_id", "-9")
        s.commit()
    resp = client.post("/system/telegram/test", data={"chat_id": ""},
                       follow_redirects=False)
    assert resp.status_code == 303
    assert calls == [("tok", "-9")]


def test_backup_manual(web):
    client, app = web
    resp = client.post("/system/backup", follow_redirects=False)
    assert resp.status_code == 303
    backups = list(Path(app.state.cfg.backup_dir).glob("wallapop-*.db"))
    assert len(backups) == 1
    page = client.get("/system")
    assert backups[0].name in page.text


def test_avisos_ops_renderizam_sem_escape_duplo(web):
    client, app = web
    from app.telegram import notify_ops
    with app.state.sf() as s:
        set_setting(s, "error_chat_id", "-9")
        notify_ops(s, "erro <class 'ConnectionError'>")
        s.commit()
    page = client.get("/system")
    assert "&lt;class" in page.text
    assert "&amp;lt;" not in page.text


# ------------------------------------------------------- config de IA (painel)

def test_pagina_sistema_mostra_procedencia_dos_campos_de_ia(web):
    client, app = web
    with app.state.sf() as s:
        set_settings(s, {"gemini_api_key": "chave-no-painel"})
    with mock.patch.dict(os.environ, {"GROQ_API_KEY": "do-env"}, clear=True):
        page = client.get("/system")
    assert page.status_code == 200
    assert "salvo aqui" in page.text
    assert "vem do .env" in page.text
    assert "padrao do codigo" in page.text


def test_pagina_sistema_mostra_nao_definido_quando_ninguem_configurou_a_ia(web):
    client, _app = web
    with mock.patch.dict(os.environ, {}, clear=True):
        page = client.get("/system")
    assert "nao definido" in page.text


def test_salvar_ia_grava_em_commit_unico(web):
    client, app = web
    commits = []

    def _on_commit(_s):
        commits.append(1)

    event.listen(app.state.sf, "after_commit", _on_commit)
    try:
        client.post("/system/ia", data={
            "gemini_api_key": "chave-gemini",
            "gemini_analyze_models": "gemini-3.5-flash-lite:500:4",
            "gemini_confirm_models": "gemini-3.6-flash:20:12",
            "groq_api_key": "chave-groq",
            "groq_model": "openai/gpt-oss-120b",
            "groq_daily_budget": "900",
            "groq_min_interval": "2.5",
            "center_lat": "41.3874",
            "center_lon": "2.1686",
        }, follow_redirects=False)
    finally:
        event.remove(app.state.sf, "after_commit", _on_commit)
    assert commits == [1]
    with app.state.sf() as s:
        assert get_setting(s, "gemini_api_key") == "chave-gemini"
        assert get_setting(s, "gemini_analyze_models") == "gemini-3.5-flash-lite:500:4"
        assert get_setting(s, "groq_daily_budget") == "900"
        assert get_setting(s, "center_lat") == "41.3874"


def test_salvar_ia_chave_em_branco_nao_apaga_valor_salvo(web):
    client, app = web
    client.post("/system/ia", data={"gemini_api_key": "primeira-chave"})
    client.post("/system/ia", data={"gemini_api_key": ""})
    with app.state.sf() as s:
        assert get_setting(s, "gemini_api_key") == "primeira-chave"


def test_salvar_ia_checkbox_remove_chave_salva(web):
    client, app = web
    client.post("/system/ia", data={"gemini_api_key": "alguma-chave"})
    client.post("/system/ia", data={"limpar_gemini_api_key": "on"})
    with app.state.sf() as s:
        assert get_setting(s, "gemini_api_key") == ""


def test_salvar_ia_cadeia_invalida_nao_grava(web):
    client, app = web
    resp = client.post("/system/ia", data={
        "gemini_analyze_models": "modelo-sem-rpd-nem-intervalo",
    }, follow_redirects=False)
    assert resp.status_code == 303
    assert "Erro" in resp.headers["location"]
    with app.state.sf() as s:
        assert get_setting(s, "gemini_analyze_models") == ""


class _FakePool:
    def __init__(self, chain=None, result=None, error=None):
        self.chain_confirm = [object()] if chain is None else chain
        self._result = result
        self._error = error

    def complete_json(self, chain, system, user):
        if self._error:
            raise self._error
        return self._result


def test_ia_test_endpoint_ok_diz_quem_respondeu(web):
    client, app = web
    app.state.ia_pool_fn = lambda: _FakePool(result=({"ok": True}, "gemini-3.6-flash"))
    resp = client.post("/system/ia/test", follow_redirects=False)
    assert resp.status_code == 303
    assert "gemini-3.6-flash" in resp.headers["location"]


def test_ia_test_endpoint_cota_esgotada(web):
    client, app = web
    app.state.ia_pool_fn = lambda: _FakePool(
        error=AllProvidersExhausted("nenhum modelo de IA disponivel agora"))
    resp = client.post("/system/ia/test", follow_redirects=False)
    assert resp.status_code == 303
    assert "cota" in resp.headers["location"]


def test_ia_test_endpoint_resposta_malformada(web):
    client, app = web
    app.state.ia_pool_fn = lambda: _FakePool(error=MalformedResponse("modelo-x"))
    resp = client.post("/system/ia/test", follow_redirects=False)
    assert resp.status_code == 303
    assert "modelo-x" in resp.headers["location"]


def test_ia_test_endpoint_sem_chaves_configuradas(web):
    client, app = web
    app.state.ia_pool_fn = lambda: _FakePool(chain=[])
    resp = client.post("/system/ia/test", follow_redirects=False)
    assert resp.status_code == 303
    assert "Configure" in resp.headers["location"]
