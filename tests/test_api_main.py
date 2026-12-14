import logging
from datetime import timedelta
from types import SimpleNamespace

import httpx

from app.api.main import create_app
from app.db import utcnow
from app.worker import WATCHDOG_STALE_S
from tests.factories import make_search


def test_health_sem_worker_responde_que_nao_esta_ok(web):
    client, _app = web
    resp = client.get("/health")
    assert resp.status_code == 200
    data = resp.json()
    assert data["ok"] is False
    assert data["worker_alive"] is False
    assert data["seconds_since_last_loop"] is None


def test_health_fica_nao_saudavel_com_worker_morto(web):
    client, app = web
    app.state.worker = SimpleNamespace(last_loop_at=None, is_alive=lambda: False)

    resp = client.get("/health")

    assert resp.status_code == 200
    assert resp.json()["ok"] is False
    assert resp.json()["worker_alive"] is False


def test_health_fica_nao_saudavel_com_heartbeat_velho(web):
    client, app = web
    app.state.worker = SimpleNamespace(
        last_loop_at=utcnow() - timedelta(seconds=WATCHDOG_STALE_S),
        is_alive=lambda: True,
    )

    resp = client.get("/health")

    assert resp.status_code == 200
    assert resp.json()["ok"] is False
    assert resp.json()["worker_alive"] is True
    assert resp.json()["seconds_since_last_loop"] >= WATCHDOG_STALE_S


def test_raiz_redireciona_para_buscas(web):
    client, app = web
    with app.state.sf() as s:
        make_search(s)
        s.commit()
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
    """The HTTP log must not copy the Telegram token or the Gemini key."""
    telegram_secret = "telegram-secret-for-test"
    gemini_secret = "gemini-secret-for-test"

    # Local responses: httpx still writes its normal INFO record, but no request
    # leaves the process.
    transport = httpx.MockTransport(
        lambda request: httpx.Response(200, json={"ok": True}, request=request)
    )

    httpx_logger = logging.getLogger("httpx")
    previous_level = httpx_logger.level
    httpx_logger.setLevel(logging.NOTSET)
    try:
        with caplog.at_level(logging.INFO):
            create_app(cfg, start_threads=False)
            with httpx.Client(transport=transport) as client:
                client.post(f"https://api.telegram.org/bot{telegram_secret}/getUpdates")
                client.post(
                    "https://generativelanguage.googleapis.com/v1beta/models/"
                    f"modelo:generateContent?key={gemini_secret}"
                )
    finally:
        httpx_logger.setLevel(previous_level)

    assert telegram_secret not in caplog.text
    assert gemini_secret not in caplog.text
