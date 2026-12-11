"""City fields in the panel: instance (Sistema), per search and local sibling."""

import json

import pytest

from app import municipios
from app.config_dinamica import valores_no_banco
from app.models import Search
from tests.factories import make_search
from tests.fakes import FakeWallapopClient, item

LINHAS = """nome,provincia,lat,lon
Bilbao,Bizkaia,43.263,-2.935
Cádiz,Cádiz,36.53,-6.29
"""
URL = "https://es.wallapop.com/search?keywords=iphone+13+pro"


@pytest.fixture(autouse=True)
def lista(tmp_path, monkeypatch):
    csv = tmp_path / "municipios.csv"
    csv.write_text(LINHAS, encoding="utf-8")
    monkeypatch.setattr(municipios, "CAMINHO", csv)
    municipios.todos.cache_clear()
    yield
    municipios.todos.cache_clear()


@pytest.fixture
def painel(web):
    client, app = web
    app.state.client_factory = lambda: FakeWallapopClient(pages=[[item("x1")]])
    return client, app


def _sistema(client, **campos):
    return client.post("/system/ia", data=campos, follow_redirects=False)


def _banco(app):
    with app.state.sf() as s:
        return valores_no_banco(s)


def _buscas(app):
    with app.state.sf() as s:
        return s.query(Search).order_by(Search.id).all()


def _criar(client, **extra):
    dados = {"name": "iPhone", "url": URL, "chat_id": "-100", "profile_key": "iphone"}
    return client.post("/searches", data=dados | extra, follow_redirects=False)


def _editar(client, busca, **extra):
    dados = {
        "name": busca.name,
        "chat_id": busca.chat_id,
        "min_score": "70",
        "interval_minutes": "30",
        "price_drop_pct": "10",
        "profile_key": "iphone",
    }
    return client.post(
        f"/searches/{busca.id}/update",
        data=dados | extra,
        headers={"accept": "application/json"},
    )


def _ponto(busca):
    params = json.loads(busca.api_params)
    return params["latitude"], params["longitude"]


def test_municipios_devolve_rotulos(painel):
    client, _app = painel
    assert client.get("/municipios?q=cadiz").json() == ["Cádiz (Cádiz)"]
    assert client.get("/municipios").json() == []


def test_sistema_grava_cidade_e_coordenadas(painel):
    client, app = painel
    _sistema(client, centro_nome="bilbao")
    banco = _banco(app)
    assert banco["centro_nome"] == "Bilbao (Bizkaia)"
    assert (banco["center_lat"], banco["center_lon"]) == ("43.263", "-2.935")


def test_sistema_recusa_cidade_desconhecida(painel):
    client, app = painel
    resp = _sistema(client, centro_nome="Atlantida")
    assert "cidade%20desconhecida" in resp.headers["location"]
    assert "centro_nome" not in _banco(app)


def test_coordenada_digitada_a_mao_apaga_o_nome_antigo(painel):
    client, app = painel
    _sistema(client, centro_nome="Bilbao")
    _sistema(client, center_lat="41.0", orig_center_lat="43.263")
    assert "centro_nome" not in _banco(app)
    assert _banco(app)["center_lat"] == "41.0"


def test_busca_nova_com_cidade_propria_leva_o_nome_para_a_local(painel):
    client, app = painel
    _sistema(client, centro_nome="Bilbao")
    _criar(client, cidade="cadiz", criar_local="on")
    principal, local = _buscas(app)
    assert principal.centro_nome == local.centro_nome == "Cádiz (Cádiz)"
    assert local.name == "iPhone · Cádiz"
    assert _ponto(principal) == _ponto(local) == ("36.53", "-6.29")


def test_busca_sem_cidade_usa_a_da_instancia(painel):
    client, app = painel
    _sistema(client, centro_nome="Bilbao")
    _criar(client, criar_local="on")
    principal, local = _buscas(app)
    assert (principal.centro_nome, principal.centro_lat) == ("", None)
    assert local.name == "iPhone · Bilbao"
    assert _ponto(local) == ("43.263", "-2.935")


def test_formulario_da_local_sugere_o_nome_sem_cidade_conhecida(painel):
    client, app = painel
    _sistema(client, center_lat="43.0", center_lon="-2.0")
    with app.state.sf() as s:
        make_search(s, name="sofa")
        s.commit()
    assert 'value="sofa · local"' in client.get("/searches").text


def test_trocar_a_cidade_move_a_busca_local(painel):
    client, app = painel
    _sistema(client, centro_nome="Bilbao")
    _criar(client, criar_local="on")
    _principal, local = _buscas(app)
    assert _editar(client, local, cidade="Cádiz (Cádiz)").json()["ok"]
    assert _ponto(_buscas(app)[1]) == ("36.53", "-6.29")


def test_salvar_outro_campo_nao_move_a_local(painel):
    client, app = painel
    _criar(client, criar_local="on")
    _principal, local = _buscas(app)
    antes = _ponto(local)
    _sistema(client, centro_nome="Bilbao")
    _editar(client, local, cidade="")
    assert _ponto(_buscas(app)[1]) == antes


def test_edicao_recusa_cidade_desconhecida(painel):
    client, app = painel
    _criar(client)
    [busca] = _buscas(app)
    resp = _editar(client, busca, cidade="Atlantida")
    assert resp.status_code == 400
    assert "Cidade desconhecida" in resp.json()["msg"]
