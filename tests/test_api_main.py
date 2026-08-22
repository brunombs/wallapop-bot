import logging

import httpx

from app.api.main import create_app


def test_health(web):
    client, _app = web
    resp = client.get("/health")
    assert resp.status_code == 200
    data = resp.json()
    assert data["ok"] is True
    assert data["worker_alive"] is False
    assert data["seconds_since_last_loop"] is None


def test_raiz_redireciona_para_buscas(web):
    client, _app = web
    resp = client.get("/", follow_redirects=False)
    assert resp.status_code in (302, 303, 307)
    assert resp.headers["location"] == "/searches"


def test_import_do_modulo_nao_cria_banco(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    import importlib

    import app.api.main as main_module
    importlib.reload(main_module)
    assert not (tmp_path / "data").exists()


def test_app_nao_registra_segredos_presentes_em_urls_http(cfg, caplog):
    """O log HTTP nao pode copiar token do Telegram nem chave do Gemini."""
    telegram_secret = "telegram-secret-for-test"
    gemini_secret = "gemini-secret-for-test"

    # Respostas locais: o httpx ainda produz seu registro INFO normal, mas
    # nenhuma requisicao sai do processo.
    transport = httpx.MockTransport(
        lambda request: httpx.Response(200, json={"ok": True}, request=request))

    httpx_logger = logging.getLogger("httpx")
    previous_level = httpx_logger.level
    httpx_logger.setLevel(logging.NOTSET)
    try:
        with caplog.at_level(logging.INFO):
            create_app(cfg, start_threads=False)
            with httpx.Client(transport=transport) as client:
                client.post(
                    f"https://api.telegram.org/bot{telegram_secret}/getUpdates")
                client.post(
                    "https://generativelanguage.googleapis.com/v1beta/models/"
                    f"modelo:generateContent?key={gemini_secret}")
    finally:
        httpx_logger.setLevel(previous_level)

    assert telegram_secret not in caplog.text
    assert gemini_secret not in caplog.text
