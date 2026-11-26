import json
import re
import uuid
from pathlib import Path

import pytest

from app.wallapop.client import (
    WallapopBlocked,
    WallapopClient,
    WallapopError,
    WallapopNotFound,
    WallapopSchemaError,
    build_headers,
    normalize_detail,
    normalize_search_item,
    normalize_user_profile,
    normalize_user_stats,
    taxonomy_ids,
)

FIXTURES = Path(__file__).parent / "fixtures"


def load(name):
    return json.loads((FIXTURES / name).read_text())


def test_normalize_search_item_contra_fixture_real():
    raw = load("search_page_full.json")["data"]["section"]["payload"]["items"][0]
    item = normalize_search_item(raw)
    assert item["id"] == str(raw["id"])
    assert isinstance(item["price"], float)
    assert isinstance(item["reserved"], bool)
    assert isinstance(item["shipping"], bool)
    assert isinstance(item["bumped"], bool)
    assert item["title"]
    assert item["web_slug"]
    # A API real embrulha is_refurbished em {"flag": bool}, igual reserved e
    # shipping. Este item nao e refurbished; trava a extracao correta do
    # sinalizador (e nao a mera presenca da chave no payload).
    assert raw["is_refurbished"] == {"flag": False}
    assert item["refurbished"] is False
    assert item["reserved"] == bool((raw.get("reserved") or {}).get("flag"))
    # Envio segue a escolha do vendedor (user_allows_shipping), nao a
    # capacidade da plataforma (item_is_shippable).
    assert item["shipping"] == raw["shipping"]["user_allows_shipping"]


def test_shipping_da_fixture_real_diverge_de_item_is_shippable():
    # Na fixture real ha itens com item_is_shippable=true e
    # user_allows_shipping=false: ler o campo errado inverteria o envio deles.
    itens = load("search_page_full.json")["data"]["section"]["payload"]["items"]
    divergentes = [i for i in itens
                   if (i.get("shipping") or {}).get("item_is_shippable")
                   and not (i.get("shipping") or {}).get("user_allows_shipping")]
    assert len(divergentes) >= 3
    assert all(normalize_search_item(i)["shipping"] is False for i in divergentes)


def _item_bruto(**kw) -> dict:
    """Item cru minimo da busca (id, title e price sao os campos exigidos)."""
    base = {"id": "abc123", "title": "iPhone 13 Pro",
            "price": {"amount": 250.0, "currency": "EUR"}}
    base.update(kw)
    return base


def test_shipping_usa_user_allows_shipping():
    raw = _item_bruto(shipping={"item_is_shippable": True, "user_allows_shipping": False})
    assert normalize_search_item(raw)["shipping"] is False


def test_shipping_cai_para_item_is_shippable_quando_user_ausente():
    raw = _item_bruto(shipping={"item_is_shippable": True})
    assert normalize_search_item(raw)["shipping"] is True


def test_shipping_ausente_e_desconhecido_nunca_falso():
    raw = _item_bruto(shipping=None)
    assert normalize_search_item(raw)["shipping"] is None


def test_normalize_search_item_rejeita_sem_campos():
    with pytest.raises(WallapopSchemaError):
        normalize_search_item({"title": "sem id nem preco"})


def test_taxonomy_ids_do_item_real_da_fixture():
    # Item usado tambem em test_normalize_search_item_contra_fixture_real
    # (iPhone 13 Pro Max), taxonomia estavel: Tecnologia > Telefonia > Smartphones.
    raw = load("search_page_full.json")["data"]["section"]["payload"]["items"][0]
    assert raw["taxonomy"] == [
        {"id": 24200, "name": "Tecnología y electrónica", "icon": "robot"},
        {"id": 24201, "name": "Telefonía: móviles y smartwatches", "icon": None},
        {"id": 9447, "name": "Smartphones", "icon": None},
    ]
    assert taxonomy_ids(raw) == {24200, 24201, 9447}


def test_taxonomy_ids_sem_campo_taxonomy_devolve_vazio():
    assert taxonomy_ids({"id": "x"}) == set()


def test_taxonomy_ids_com_taxonomy_none_devolve_vazio():
    assert taxonomy_ids({"id": "x", "taxonomy": None}) == set()


def test_normalize_detail_contra_fixture_real():
    raw = load("item_detail.json")
    det = normalize_detail(raw)
    assert det["id"]
    assert isinstance(det["attrs"], dict)
    assert isinstance(det["views"], int)
    # Na API real, o detalhe do item traz description como
    # {"original": "..."} (nao como string solta, ao contrario do item de
    # busca). O contrato exige description: str.
    assert isinstance(raw["description"], dict)
    assert isinstance(det["description"], str)
    assert det["description"]


def test_normalize_detail_traz_shipping_com_a_mesma_regra():
    raw = load("item_detail.json")
    assert raw["shipping"]["user_allows_shipping"] is True
    assert normalize_detail(raw)["shipping"] is True
    assert normalize_detail({**raw, "shipping": None})["shipping"] is None


def test_build_headers_contem_valores_exatos_esperados():
    device_id = str(uuid.uuid4())
    mpid = str(-(uuid.uuid4().int >> 65))
    headers = build_headers(device_id, mpid)
    assert headers["accept"] == "application/json, text/plain, */*"
    assert headers["accept-language"] == "es,es-ES;q=0.9"
    assert headers["deviceos"] == "0"
    assert headers["x-deviceos"] == "0"
    assert headers["x-appversion"] == "825350"
    assert headers["x-deviceid"] == device_id
    assert uuid.UUID(headers["x-deviceid"]).version == 4
    assert headers["mpid"] == mpid
    assert re.fullmatch(r"-\d+", headers["mpid"])
    assert headers["trackinguserid"] == headers["mpid"]
    assert headers["referer"] == "https://es.wallapop.com/"
    assert headers["origin"] == "https://es.wallapop.com"
    # Conjunto exato de chaves: nenhum header residual ou faltante passa.
    assert set(headers.keys()) == {
        "accept",
        "accept-language",
        "deviceos",
        "x-deviceos",
        "x-appversion",
        "x-deviceid",
        "mpid",
        "trackinguserid",
        "referer",
        "origin",
    }


def test_client_gera_identidade_por_sessao_diferente_entre_instancias(cfg):
    client_a = WallapopClient(cfg, sleep=lambda _s: None)
    client_b = WallapopClient(cfg, sleep=lambda _s: None)
    assert client_a._headers["x-deviceid"] != client_b._headers["x-deviceid"]
    assert client_a._headers["mpid"] != client_b._headers["mpid"]
    assert uuid.UUID(client_a._headers["x-deviceid"]).version == 4
    assert uuid.UUID(client_b._headers["x-deviceid"]).version == 4


def test_client_mantem_mesma_identidade_em_requests_consecutivos(cfg):
    payload = load("search_page_full.json")
    client = make_client(cfg, [_Resp(200, payload), _Resp(200, payload)])
    deviceid_inicial = client._headers["x-deviceid"]
    mpid_inicial = client._headers["mpid"]
    client.search_page({"keywords": "iphone"})
    assert client._headers["x-deviceid"] == deviceid_inicial
    assert client._headers["mpid"] == mpid_inicial
    client.search_page({"keywords": "iphone"})
    assert client._headers["x-deviceid"] == deviceid_inicial
    assert client._headers["mpid"] == mpid_inicial


def test_search_page_envia_os_headers_endurecidos_da_sessao(cfg):
    payload = load("search_page_full.json")
    client = make_client(cfg, [_Resp(200, payload)])
    client.search_page({"keywords": "iphone"})
    assert client._session.calls[-1]["headers"] == client._headers


def test_item_detail_envia_os_headers_endurecidos_da_sessao(cfg):
    payload = load("item_detail.json")
    client = make_client(cfg, [_Resp(200, payload)])
    client.item_detail("abc123")
    assert client._session.calls[-1]["headers"] == client._headers


def test_item_detail_monta_url_e_normaliza(cfg):
    payload = load("item_detail.json")
    client = make_client(cfg, [_Resp(200, payload)])
    detail = client.item_detail("abc123")
    assert client._session.calls[-1]["url"].endswith("/api/v3/items/abc123")
    assert "id" in detail
    assert isinstance(detail["description"], str)
    assert isinstance(detail["attrs"], dict)
    assert isinstance(detail["views"], int)
    assert isinstance(detail["favorites"], int)


class _Resp:
    def __init__(self, status_code, payload):
        self.status_code = status_code
        self._payload = payload

    def json(self):
        if isinstance(self._payload, Exception):
            raise self._payload
        return self._payload


class _FakeSession:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def get(self, url, params=None, headers=None, timeout=None):
        self.calls.append({"url": url, "params": dict(params or {}),
                           "headers": dict(headers or {})})
        return self.responses.pop(0)


def make_client(cfg, responses):
    client = WallapopClient(cfg, sleep=lambda _s: None)
    client._session = _FakeSession(responses)
    return client


def test_search_page_extrai_itens_e_next_page(cfg):
    payload = load("search_page_full.json")
    client = make_client(cfg, [_Resp(200, payload)])
    items, next_page = client.search_page({"keywords": "iphone"})
    assert len(items) >= 35
    assert next_page == payload["meta"]["next_page"]
    # segunda pagina envia o token
    client._session.responses = [_Resp(200, payload)]
    client.search_page({"keywords": "iphone"}, next_page="tok123")
    assert client._session.calls[-1]["params"]["next_page"] == "tok123"


def test_bloqueio_403_levanta_wallapop_blocked(cfg):
    client = make_client(cfg, [_Resp(403, {})])
    with pytest.raises(WallapopBlocked):
        client.search_page({"keywords": "x"})


def test_retry_em_500_depois_sucesso(cfg):
    payload = load("search_page_full.json")
    client = make_client(cfg, [_Resp(500, {}), _Resp(200, payload)])
    items, _ = client.search_page({"keywords": "x"})
    assert len(items) >= 35


def test_500_persistente_vira_wallapop_error(cfg):
    client = make_client(cfg, [_Resp(500, {}), _Resp(500, {}), _Resp(500, {})])
    with pytest.raises(WallapopError):
        client.search_page({"keywords": "x"})


def test_formato_inesperado_vira_schema_error(cfg):
    client = make_client(cfg, [_Resp(200, {"data": {}})])
    with pytest.raises(WallapopSchemaError):
        client.search_page({"keywords": "x"})


def test_normalize_detail_preserva_o_valor_de_maquina_do_estado():
    """O menu de estado tem DUAS leituras, e as duas precisam sobreviver.

    `text` e o que a pessoa le no painel ("Como nuevo"); `value` e o que o
    codigo compara (`as_good_as_new`, `has_given_it_all`). Guardar so o texto
    matava a unica porta que cruza a declaracao de DEFEITO com a descricao,
    porque nenhuma string de exibicao casa com o valor de maquina.
    """
    raw = load("item_detail.json")
    attrs = normalize_detail(raw)["attrs"]
    assert attrs["condition"] == "Como nuevo"        # exibicao, intacta
    assert attrs["condition_value"] == "as_good_as_new"


def test_normalize_detail_sem_valor_de_maquina_nao_inventa_a_chave():
    raw = load("item_detail.json")
    sem_value = {**raw["type_attributes"],
                 "condition": {"title": "Estado", "text": "Como nuevo"}}
    attrs = normalize_detail({**raw, "type_attributes": sem_value})["attrs"]
    assert attrs["condition"] == "Como nuevo"
    assert "condition_value" not in attrs


class _GateFalso:
    def __init__(self):
        self.vezes = 0

    def wait(self):
        self.vezes += 1


def test_toda_requisicao_pede_a_vez_a_fila_unica(cfg):
    """O espacamento nao mora mais no cliente: ele pede a vez ao portao.

    Sem a fila unica, worker e prévia do painel espacavam cada um por sua
    conta e a soma dos dois batia no Wallapop mais rapido que qualquer um.
    """
    gate = _GateFalso()
    client = make_client(cfg, [_Resp(200, load("search_page_full.json"))])
    client._gate = gate
    client.search_page({"keywords": "x"})
    assert gate.vezes == 1


def test_cada_retentativa_tambem_pede_a_vez(cfg):
    gate = _GateFalso()
    client = make_client(cfg, [_Resp(500, {}), _Resp(200, load("search_page_full.json"))])
    client._gate = gate
    client.search_page({"keywords": "x"})
    assert gate.vezes == 2


# --------------------------------------------------- perfil do vendedor


def test_normalize_user_profile_contra_fixture_real():
    raw = load("user_profile.json")
    perfil = normalize_user_profile(raw)
    assert perfil["id"] == raw["id"]
    assert perfil["tipo"] == raw["type"]
    # `register_date` vem em MILISSEGUNDOS de epoch, como `created_at` do item.
    assert perfil["registrado_em_ms"] == raw["register_date"] > 1_000_000_000_000
    assert perfil["featured"] is False
    assert perfil["raw"] is raw


def test_normalize_user_profile_sem_register_date_e_none_nunca_zero():
    # "Nao veio" nao e "registrado na epoch": zero aqui viraria uma conta de
    # 1970, ou seja, velhissima — exatamente o veredito oposto ao seguro.
    perfil = normalize_user_profile({"id": "u1", "type": "normal"})
    assert perfil["registrado_em_ms"] is None


def test_normalize_user_profile_rejeita_sem_id():
    with pytest.raises(WallapopSchemaError):
        normalize_user_profile({"type": "normal"})


def test_normalize_user_stats_contra_fixture_real():
    raw = load("user_stats.json")
    stats = normalize_user_stats(raw)
    # A API entrega os contadores como LISTA de {"type", "value"}, e nao como
    # objeto: ler `raw["counters"]["sells"]` levantaria TypeError em producao.
    assert isinstance(raw["counters"], list)
    assert stats["vendas"] == 0
    assert stats["avaliacoes"] == 0
    assert stats["denuncias"] == 0
    assert stats["nota"] == 0.0


def test_normalize_user_stats_le_contadores_de_um_vendedor_movimentado():
    # Formato real medido em 03/09/2026 no vendedor kp6113q42g65.
    raw = {"counters": [{"type": "publish", "value": 25},
                        {"type": "buys", "value": 5},
                        {"type": "sells", "value": 45},
                        {"type": "reviews", "value": 24},
                        {"type": "sold", "value": 42},
                        {"type": "reports_received", "value": 1}],
           "rating_average": 4.8}
    stats = normalize_user_stats(raw)
    assert stats == {"vendas": 45, "avaliacoes": 24, "denuncias": 1,
                     "nota": 4.8, "raw": raw}


def test_normalize_user_stats_contador_ausente_e_none_nunca_zero():
    # `None` significa "a API nao disse"; `0` significa "nunca vendeu". Confundir
    # os dois faz a regra do vendedor suspeito acusar quem ela nao mediu.
    stats = normalize_user_stats({"counters": [], "rating_average": None})
    assert stats["vendas"] is None
    assert stats["avaliacoes"] is None
    assert stats["nota"] is None


def test_user_profile_monta_url_e_normaliza(cfg):
    client = make_client(cfg, [_Resp(200, load("user_profile.json"))])
    perfil = client.user_profile("abc123")
    assert client._session.calls[-1]["url"].endswith("/api/v3/users/abc123")
    assert client._session.calls[-1]["headers"] == client._headers
    assert perfil["registrado_em_ms"]


def test_user_stats_monta_url_e_normaliza(cfg):
    client = make_client(cfg, [_Resp(200, load("user_stats.json"))])
    stats = client.user_stats("abc123")
    assert client._session.calls[-1]["url"].endswith("/api/v3/users/abc123/stats")
    assert stats["vendas"] == 0


def test_404_vira_excecao_propria_e_nao_e_retentado(cfg):
    # Conta apagada ou banida devolve 404, e isso NAO e raro: o vendedor do
    # primeiro item da fixture de busca (gravada em 06/08/2026) ja tinha sumido
    # em 03/09/2026. Retentar um 404 gastaria tres vezes o orcamento anti-ban
    # para receber a mesma resposta definitiva.
    client = make_client(cfg, [_Resp(404, {})])
    with pytest.raises(WallapopNotFound):
        client.user_profile("sumido")
    assert len(client._session.calls) == 1


def test_wallapop_not_found_e_um_wallapop_error(cfg):
    # `_fetch_detail_safe` (app/sweeps.py) captura WallapopError e devolve None.
    # Se o 404 deixasse de ser um WallapopError, um item apagado passaria a
    # derrubar a varredura inteira em vez de ser pulado.
    assert issubclass(WallapopNotFound, WallapopError)
    assert not issubclass(WallapopNotFound, WallapopBlocked)


def test_coordenada_sai_na_busca_e_no_detalhe_de_qualquer_anuncio():
    from app.wallapop.client import normalize_detail, normalize_search_item

    local = {"latitude": 39.49, "longitude": -6.58, "city": "Arroyo de la Luz"}
    busca = normalize_search_item(
        {"id": "a", "title": "iPhone", "price": {"amount": 500.0},
         "location": local})
    assert busca["coordenadas"] == {"lat": 39.49, "lon": -6.58}
    attrs = normalize_detail({"id": "a", "location": local})["attrs"]
    assert (attrs["lat"], attrs["lon"]) == (39.49, -6.58)
