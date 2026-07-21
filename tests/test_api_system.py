from pathlib import Path

from app.settings_store import get_setting, set_setting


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
