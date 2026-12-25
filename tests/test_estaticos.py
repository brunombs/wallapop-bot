"""Versioned static URLs and their cache headers (app/api/estaticos.py)."""

import hashlib
import os
import re

import pytest

from app.api import estaticos

COM_VERSAO = ("style.css", "app.js", "tema.js", "favicon.svg")
GUARDA = "private, max-age=31536000, immutable"


def _hash(nome):
    return hashlib.sha256((estaticos.PASTA / nome).read_bytes()).hexdigest()[:10]


def test_hash_muda_quando_o_conteudo_muda(tmp_path, monkeypatch):
    monkeypatch.setattr(estaticos, "PASTA", tmp_path)
    arq = tmp_path / "a.css"
    arq.write_text("body{}")
    antes = estaticos.url_estatica("a.css")
    assert estaticos.url_estatica("a.css") == antes

    arq.write_text("body{color:red}")
    depois = estaticos.url_estatica("a.css")
    assert depois != antes

    # Same size, only the date tells them apart.
    arq.write_text("body{color:tan}")
    os.utime(arq, ns=(1, 1))
    assert estaticos.url_estatica("a.css") != depois

    # Same content with another date keeps the URL.
    arq.write_text("body{}")
    assert estaticos.url_estatica("a.css") == antes


@pytest.mark.parametrize("nome", COM_VERSAO)
def test_cabecalho_depende_da_versao_pedida(web, nome):
    client, _ = web
    certo = f"/static/{nome}?v={_hash(nome)}"
    assert client.get(certo).headers["cache-control"] == GUARDA
    for url in (
        f"/static/{nome}",
        f"/static/{nome}?v=",
        f"/static/{nome}?v=0000000000",
        f"/static/{nome}?v={_hash(nome)}x",
    ):
        assert client.get(url).headers["cache-control"] == "no-cache", url


@pytest.mark.parametrize("sufixo", ["", "?v=0000000000", None])
def test_revalidacao_continua_respondendo_304(web, sufixo):
    client, _ = web
    url = "/static/style.css" + (f"?v={_hash('style.css')}" if sufixo is None else sufixo)
    r = client.get(url)
    r2 = client.get(url, headers={"If-None-Match": r.headers["etag"]})
    assert r2.status_code == 304
    assert r2.headers["cache-control"] == r.headers["cache-control"]


def _urls(html):
    return re.findall(r'(?:src|href)="(/static/[^"]+)"', html)


def test_paginas_apontam_para_a_url_versionada(web):
    client, _ = web
    esperadas = {f"/static/{n}?v={_hash(n)}" for n in COM_VERSAO}
    assert set(_urls(client.get("/searches").text)) == esperadas
    client.cookies.clear()
    r = client.get("/login")
    assert r.status_code == 200
    assert set(_urls(r.text)) == esperadas - {f"/static/app.js?v={_hash('app.js')}"}
