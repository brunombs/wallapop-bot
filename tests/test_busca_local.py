"""The "Criar versao local" button: a search's sibling, limited to a radius."""

import json
import re
from urllib.parse import parse_qs, urlparse

from app.models import Search
from app.settings_store import set_setting
from tests.factories import make_search
from tests.fakes import FakeWallapopClient, item

CENTRO = ("39.4765", "-6.3722")


def _nacional(app, **kw) -> int:
    app.state.client_factory = lambda: FakeWallapopClient(pages=[[item("x1")]])
    dados = dict(
        name="iPhone 15 Pro Max",
        url="https://es.wallapop.com/search?keywords=iphone+15+pro+max"
        "&shipping=true&min_sale_price=200",
        api_params=json.dumps(
            {
                "keywords": "iphone 15 pro max",
                "min_sale_price": "200",
                "is_shippable": "true",
                "source": "search_box",
                "latitude": "40.4168",
                "longitude": "-3.7038",
            }
        ),
        teto_eur=500,
        margem_pct=15,
        min_score=65,
        price_drop_pct=8,
        profile_key="iphone",
        variantes_permitidas="iphone_15_pro_max*",
        chat_id="-100555",
        telegram_topic_id=12,
        bloquear_vendedor_suspeito=False,
        interval_minutes=5,
    )
    dados.update(kw)
    with app.state.sf() as s:
        set_setting(s, "center_lat", CENTRO[0])
        set_setting(s, "center_lon", CENTRO[1])
        search_id = make_search(s, **dados).id
        s.commit()
    return search_id


def _criar_local(client, origem_id, **extra):
    dados = {
        "name": "iPhone 15 Pro Max · Cáceres",
        "raio_km": "25",
        "teto_eur": "500",
        "interval_minutes": "30",
    }
    dados.update(extra)
    return client.post(f"/searches/{origem_id}/local", data=dados, follow_redirects=False)


def _locais(app, origem_id):
    with app.state.sf() as s:
        return s.query(Search).filter_by(origem_id=origem_id).all()


def test_cria_a_local_copiando_a_busca_e_tirando_o_envio(web):
    client, app = web
    origem = _nacional(app)
    assert _criar_local(client, origem).status_code == 303
    [local] = _locais(app, origem)
    params = json.loads(local.api_params)
    assert params == {
        "keywords": "iphone 15 pro max",
        "min_sale_price": "200",
        "source": "search_box",
        "distance_in_km": "25",
        "latitude": CENTRO[0],
        "longitude": CENTRO[1],
    }
    assert local.exige_envio is False
    consulta = parse_qs(urlparse(local.url).query)
    assert consulta == {
        "keywords": ["iphone 15 pro max"],
        "min_sale_price": ["200"],
        "distance_in_km": ["25"],
    }
    assert (local.teto_eur, local.margem_pct, local.min_score, local.price_drop_pct) == (
        500,
        15,
        65,
        8,
    )
    assert local.profile_key == "iphone"
    assert local.variantes_permitidas == "iphone_15_pro_max*"
    assert local.chat_id == "-100555"
    assert local.bloquear_vendedor_suspeito is False
    assert local.interval_minutes == 30
    assert local.notify_enabled is True
    assert local.notify_backlog is True
    assert local.baseline_done is False
    # its own topic: does not inherit the national one
    assert local.telegram_topic_id != 12


def test_padroes_da_rota_sao_25_km_e_30_minutos(web):
    client, app = web
    origem = _nacional(app)
    client.post(f"/searches/{origem}/local", data={"name": "local"}, follow_redirects=False)
    [local] = _locais(app, origem)
    assert json.loads(local.api_params)["distance_in_km"] == "25"
    assert local.interval_minutes == 30
    assert local.teto_eur is None


def test_nao_cria_segunda_irma_viva_mas_recria_depois_de_arquivar(web):
    client, app = web
    origem = _nacional(app)
    _criar_local(client, origem)
    _criar_local(client, origem)
    [local] = _locais(app, origem)
    client.post(f"/searches/{local.id}/archive", data={"topico": "manter"})
    _criar_local(client, origem)
    assert len(_locais(app, origem)) == 2


def test_local_de_uma_local_e_recusada(web):
    client, app = web
    origem = _nacional(app)
    _criar_local(client, origem)
    [local] = _locais(app, origem)
    _criar_local(client, local.id)
    assert _locais(app, local.id) == []


def test_raio_fora_da_faixa_e_recusado(web):
    client, app = web
    origem = _nacional(app)
    for raio in ("0", "2001", "abc"):
        _criar_local(client, origem, raio_km=raio)
    assert _locais(app, origem) == []


def test_botao_so_aparece_em_quem_ainda_nao_tem_local(web):
    client, app = web
    origem = _nacional(app)
    acao = f'action="/searches/{origem}/local"'
    assert acao in client.get("/searches").text
    _criar_local(client, origem)
    [local] = _locais(app, origem)
    pagina = client.get("/searches").text
    assert acao not in pagina
    assert f'action="/searches/{local.id}/local"' not in pagina
    # the local radius shows in its editor, with the saved value
    assert re.search(r'name="raio_km"[^>]*value="25"', pagina)


def _editar(client, busca, **extra):
    dados = {
        "name": busca.name,
        "chat_id": busca.chat_id,
        "min_score": "65",
        "interval_minutes": "30",
        "price_drop_pct": "8",
        "profile_key": "iphone",
    }
    dados.update(extra)
    return client.post(f"/searches/{busca.id}/update", data=dados, follow_redirects=False)


def test_editar_o_raio_muda_params_url_e_descarta_cursores(web):
    client, app = web
    origem = _nacional(app)
    _criar_local(client, origem)
    [local] = _locais(app, origem)
    with app.state.sf() as s:
        busca = s.get(Search, local.id)
        busca.full_sweep_cursor = "x"
        busca.incremental_sweep_cursor = "y"
        s.commit()
    _editar(client, local, raio_km="40")
    with app.state.sf() as s:
        busca = s.get(Search, local.id)
        assert json.loads(busca.api_params)["distance_in_km"] == "40"
        assert parse_qs(urlparse(busca.url).query)["distance_in_km"] == ["40"]
        assert busca.full_sweep_cursor is None
        assert busca.incremental_sweep_cursor is None


def test_editar_sem_mudar_o_raio_preserva_os_cursores(web):
    client, app = web
    origem = _nacional(app)
    _criar_local(client, origem)
    [local] = _locais(app, origem)
    with app.state.sf() as s:
        s.get(Search, local.id).full_sweep_cursor = "x"
        s.commit()
    _editar(client, local, raio_km="25")
    with app.state.sf() as s:
        assert s.get(Search, local.id).full_sweep_cursor == "x"
