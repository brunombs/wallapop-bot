"""Text responses are gzipped; photos, ranges and small bodies are not."""

import gzip
import json

import pytest

from app import fotos
from app.api.seguranca import CABECALHOS
from tests.factories import make_listing, make_search
from tests.test_api_revisao import _notif, _sil

GZIP = {"Accept-Encoding": "gzip"}
PURO = {"Accept-Encoding": "identity"}


def _pede(client, url, cabecalhos):
    """Response plus the body as it went over the wire, not decoded."""
    with client.stream("GET", url, headers=cabecalhos, follow_redirects=False) as r:
        return r, b"".join(r.iter_raw())


@pytest.fixture
def cheio(web):
    client, app = web
    with app.state.sf() as s:
        for i in range(5):
            b = make_search(s, name=f"busca-{i}")
            _notif(s, b, make_listing(s, b, title=f"Enviado {i}"))
            _sil(s, b, make_listing(s, b, title=f"Calado {i}"))
        s.commit()
    return client, app


@pytest.mark.parametrize(
    "url",
    [
        "/searches",
        "/listings",
        "/enviados",
        "/calados",
        "/revisao",
        "/system",
        "/setup/busca",
        "/static/app.js",
        "/static/style.css",
    ],
)
def test_texto_vai_comprimido_e_igual_ao_original(cheio, url):
    client, _app = cheio
    client.get(url)  # the first visit may still settle the session and menu
    puro, corpo = _pede(client, url, PURO)
    comprimido, na_rede = _pede(client, url, GZIP)
    assert puro.status_code == comprimido.status_code == 200
    assert "content-encoding" not in puro.headers
    assert int(puro.headers["content-length"]) == len(corpo)
    assert comprimido.headers["content-encoding"] == "gzip"
    assert int(comprimido.headers["content-length"]) == len(na_rede) < len(corpo)
    assert gzip.decompress(na_rede) == corpo
    for resposta in (puro, comprimido):
        assert "Accept-Encoding" in resposta.headers["vary"]
        for nome, valor in CABECALHOS.items():
            assert resposta.headers[nome] == valor


def test_cookie_de_sessao_continua_na_resposta_comprimida(cheio):
    client, _app = cheio
    # The cookie is only sent when the session changes, as in a first visit.
    client.cookies.clear()
    puro, _ = _pede(client, "/login", PURO)
    client.cookies.clear()
    comprimido, _ = _pede(client, "/login", GZIP)
    assert comprimido.headers["content-encoding"] == "gzip"
    assert comprimido.headers["set-cookie"].startswith("sessao=")
    assert comprimido.headers["vary"] == puro.headers["vary"]


def test_json_vai_comprimido(cheio):
    client, _app = cheio
    puro, corpo = _pede(client, "/revisao/export.json", PURO)
    comprimido, na_rede = _pede(client, "/revisao/export.json", GZIP)
    assert comprimido.headers["content-encoding"] == "gzip"
    assert comprimido.headers["content-disposition"] == puro.headers["content-disposition"]
    original, voltou = json.loads(corpo), json.loads(gzip.decompress(na_rede))
    del original["gerado_em"], voltou["gerado_em"]
    assert voltou == original


def test_foto_nao_e_comprimida(web, cfg):
    client, app = web
    with app.state.sf() as s:
        b = make_search(s)
        nid = _notif(s, b, make_listing(s, b), foto_status="ok").id
        s.commit()
    caminho = fotos.caminho_da_foto(cfg, nid)
    caminho.parent.mkdir(parents=True, exist_ok=True)
    foto = b"\xff\xd8" + bytes(5000)
    caminho.write_bytes(foto)
    r, corpo = _pede(client, f"/enviados/{nid}/foto", GZIP)
    assert r.status_code == 200
    assert "content-encoding" not in r.headers
    assert corpo == foto


@pytest.mark.parametrize("faixa", ["bytes=0-99", "bytes=100-", "bytes=0-"])
def test_pedido_com_range_nao_e_comprimido(web, faixa):
    client, _app = web
    _, inteiro = _pede(client, "/static/style.css", PURO)
    r, corpo = _pede(client, "/static/style.css", {**GZIP, "Range": faixa})
    inicio, fim = faixa.removeprefix("bytes=").split("-")
    assert r.status_code == 206
    assert "content-encoding" not in r.headers
    assert corpo == inteiro[int(inicio) : int(fim) + 1 if fim else None]


def test_estatico_ainda_responde_304(web):
    client, _app = web
    primeira, _ = _pede(client, "/static/style.css", GZIP)
    etag = primeira.headers["etag"]
    r, corpo = _pede(client, "/static/style.css", {**GZIP, "If-None-Match": etag})
    assert r.status_code == 304
    assert corpo == b""
    assert r.headers["etag"] == etag
    assert "content-encoding" not in r.headers


@pytest.mark.parametrize("url", ["/health", "/", "/static/tema.js"])
def test_resposta_pequena_vai_sem_gzip(cheio, url):
    client, _app = cheio
    puro, corpo = _pede(client, url, PURO)
    r, na_rede = _pede(client, url, GZIP)
    assert len(corpo) < 1000
    assert "content-encoding" not in r.headers
    assert na_rede == corpo
    assert r.status_code == puro.status_code
