"""CSRF token, Origin check and security headers."""

import re
from dataclasses import replace
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.api.main import create_app
from app.settings_store import get_setting
from tests.conftest import token_csrf

DADOS = {"error_chat_id": "-100"}
TEMPLATES = Path(__file__).resolve().parent.parent / "app" / "api" / "templates"


def _gravado(app) -> str:
    with app.state.sf() as s:
        return get_setting(s, "error_chat_id")


def test_post_sem_token_e_recusado(web):
    client, app = web
    del client.headers["X-CSRF-Token"]
    resp = client.post("/system/telegram", data=DADOS, follow_redirects=False)
    assert resp.status_code == 403
    assert _gravado(app) == ""


@pytest.mark.parametrize("onde", ["cabecalho", "campo"])
def test_post_com_token_errado_e_recusado(web, onde):
    client, app = web
    del client.headers["X-CSRF-Token"]
    dados = dict(DADOS)
    cabecalhos = {}
    if onde == "campo":
        dados["csrf_token"] = "errado"
    else:
        cabecalhos["X-CSRF-Token"] = "errado"
    resp = client.post("/system/telegram", data=dados, headers=cabecalhos, follow_redirects=False)
    assert resp.status_code == 403
    assert _gravado(app) == ""


def test_post_com_token_no_campo_passa(web):
    client, app = web
    token = client.headers.pop("X-CSRF-Token")
    resp = client.post(
        "/system/telegram", data={**DADOS, "csrf_token": token}, follow_redirects=False
    )
    assert resp.status_code == 303
    assert _gravado(app) == "-100"


def test_formulario_multipart_tambem_vale(web):
    client, app = web
    token = client.headers.pop("X-CSRF-Token")
    resp = client.post(
        "/system/telegram",
        data={**DADOS, "csrf_token": token},
        files={"anexo": ("a.txt", b"x")},
        follow_redirects=False,
    )
    assert resp.status_code == 303
    assert _gravado(app) == "-100"


def test_recusa_de_pedido_do_js_vem_em_json(web):
    client, _app = web
    del client.headers["X-CSRF-Token"]
    resp = client.post("/system/telegram", headers={"Accept": "application/json"})
    assert resp.status_code == 403
    assert resp.json()["ok"] is False


@pytest.mark.parametrize("origem", ["http://malicioso.example", "null"])
def test_origin_de_fora_e_recusado(web, origem):
    client, app = web
    resp = client.post("/system/telegram", data=DADOS, headers={"Origin": origem})
    assert resp.status_code == 403
    assert _gravado(app) == ""


def test_origin_do_proprio_painel_passa(web):
    client, app = web
    # https behind a proxy: only the host is compared
    client.post("/system/telegram", data=DADOS, headers={"Origin": "https://testserver"})
    assert _gravado(app) == "-100"


def test_csrf_vale_mesmo_com_auth_off(cfg):
    app = create_app(replace(cfg, auth=False), start_threads=False)
    with TestClient(app) as client:
        assert client.post("/system/telegram", data=DADOS).status_code == 403
        dados = {**DADOS, "csrf_token": token_csrf(client, "/system")}
        resp = client.post("/system/telegram", data=dados, follow_redirects=False)
    assert resp.status_code == 303
    assert _gravado(app) == "-100"


def test_login_sem_token_e_recusado(cfg):
    app = create_app(cfg, start_threads=False)
    with TestClient(app) as client:
        resp = client.post("/login", data={"usuario": "a", "senha": "b"})
    assert resp.status_code == 403


def test_todo_formulario_post_leva_o_token():
    faltando = []
    for arquivo in sorted(TEMPLATES.glob("*.html")):
        for bloco in re.findall(r'<form\b[^>]*method="post".*?</form>', arquivo.read_text(), re.S):
            if "{{ csrf() }}" not in bloco:
                faltando.append((arquivo.name, bloco.splitlines()[0]))
    assert not faltando


def test_paginas_levam_o_token_para_o_js(web):
    client, _app = web
    assert f'name="csrf-token" content="{client.headers["X-CSRF-Token"]}"' in (
        client.get("/searches").text
    )


@pytest.mark.parametrize("rota", ["/system", "/login", "/static/app.js", "/health"])
def test_cabecalhos_de_seguranca(web, rota):
    client, _app = web
    cabecalhos = client.get(rota).headers
    assert cabecalhos["x-frame-options"] == "DENY"
    assert cabecalhos["x-content-type-options"] == "nosniff"
    assert cabecalhos["referrer-policy"] == "same-origin"
    csp = cabecalhos["content-security-policy"]
    assert "default-src 'self'" in csp
    assert "script-src" not in csp


def test_templates_nao_usam_script_inline():
    """The CSP blocks inline scripts and `on...` handlers; JSON data blocks are not scripts."""
    for arquivo in TEMPLATES.glob("*.html"):
        texto = arquivo.read_text()
        assert not re.search(r"\son[a-z]+=", texto), arquivo.name
        assert not re.search(r'<script(?![^>]*(\bsrc=|type="application/json"))', texto), (
            arquivo.name
        )
