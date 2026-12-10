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
    # The real API wraps is_refurbished in {"flag": bool}, like reserved and
    # shipping. This item is not refurbished; checks the flag value, not just
    # the key's presence.
    assert raw["is_refurbished"] == {"flag": False}
    assert item["refurbished"] is False
    assert item["reserved"] == bool((raw.get("reserved") or {}).get("flag"))
    # Shipping follows the seller's choice (user_allows_shipping), not the
    # platform capability (item_is_shippable).
    assert item["shipping"] == raw["shipping"]["user_allows_shipping"]


def test_shipping_da_fixture_real_diverge_de_item_is_shippable():
    # The real fixture has items with item_is_shippable=true and
    # user_allows_shipping=false: reading the wrong field would flip them.
    itens = load("search_page_full.json")["data"]["section"]["payload"]["items"]
    divergentes = [
        i
        for i in itens
        if (i.get("shipping") or {}).get("item_is_shippable")
        and not (i.get("shipping") or {}).get("user_allows_shipping")
    ]
    assert len(divergentes) >= 3
    assert all(normalize_search_item(i)["shipping"] is False for i in divergentes)


def _item_bruto(**kw) -> dict:
    """Minimal raw search item (id, title and price are required)."""
    base = {"id": "abc123", "title": "iPhone 13 Pro", "price": {"amount": 250.0, "currency": "EUR"}}
    base.update(kw)
    return base


@pytest.mark.parametrize(
    "shipping, esperado",
    [
        ({"item_is_shippable": True, "user_allows_shipping": False}, False),
        ({"item_is_shippable": True}, True),
        # unknown is never False
        (None, None),
    ],
    ids=["vendedor-recusa-envio", "sem-escolha-vale-item_is_shippable", "ausente-e-desconhecido"],
)
def test_shipping_do_item_de_busca_segue_a_escolha_do_vendedor(shipping, esperado):
    raw = _item_bruto(shipping=shipping)
    assert normalize_search_item(raw)["shipping"] is esperado


def test_normalize_search_item_sem_id_e_preco_levanta_erro_de_formato():
    with pytest.raises(WallapopSchemaError):
        normalize_search_item({"title": "sem id nem preco"})


def test_normalize_detail_contra_fixture_real():
    raw = load("item_detail.json")
    det = normalize_detail(raw)
    assert det["id"]
    assert isinstance(det["attrs"], dict)
    assert isinstance(det["views"], int)
    # In the real API the item detail has description as {"original": "..."},
    # unlike the search item. The contract requires description: str.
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
    # Exact key set: no leftover or missing header gets through.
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
        self.calls.append(
            {"url": url, "params": dict(params or {}), "headers": dict(headers or {})}
        )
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
    # the second page sends the token
    client._session.responses = [_Resp(200, payload)]
    client.search_page({"keywords": "iphone"}, next_page="tok123")
    assert client._session.calls[-1]["params"]["next_page"] == "tok123"


def test_bloqueio_403_levanta_wallapop_blocked(cfg):
    client = make_client(cfg, [_Resp(403, {})])
    with pytest.raises(WallapopBlocked):
        client.search_page({"keywords": "x"})


def test_500_seguido_de_sucesso_e_retentado(cfg):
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
    """The condition menu has two readings and both must survive.

    `text` is what the panel shows ("Como nuevo"); `value` is what code compares
    (`as_good_as_new`, `has_given_it_all`). No display string matches the
    machine value.
    """
    raw = load("item_detail.json")
    attrs = normalize_detail(raw)["attrs"]
    assert attrs["condition"] == "Como nuevo"  # display text, untouched
    assert attrs["condition_value"] == "as_good_as_new"


def test_normalize_detail_sem_valor_de_maquina_nao_inventa_a_chave():
    raw = load("item_detail.json")
    sem_value = {**raw["type_attributes"], "condition": {"title": "Estado", "text": "Como nuevo"}}
    attrs = normalize_detail({**raw, "type_attributes": sem_value})["attrs"]
    assert attrs["condition"] == "Como nuevo"
    assert "condition_value" not in attrs


class _GateFalso:
    def __init__(self):
        self.vezes = 0

    def wait(self):
        self.vezes += 1


def test_toda_requisicao_pede_a_vez_a_fila_unica(cfg):
    """Every request waits its turn at the single gate.

    Without it, the worker and the panel preview would each space requests on
    their own, and together hit Wallapop faster than either alone.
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


# --------------------------------------------------- seller profile


def test_normalize_user_profile_contra_fixture_real():
    raw = load("user_profile.json")
    perfil = normalize_user_profile(raw)
    assert perfil["id"] == raw["id"]
    assert perfil["tipo"] == raw["type"]
    # `register_date` comes in epoch milliseconds, like the item's `created_at`.
    assert perfil["registrado_em_ms"] == raw["register_date"] > 1_000_000_000_000
    assert perfil["featured"] is False
    assert perfil["raw"] is raw


def test_normalize_user_profile_sem_register_date_e_none_nunca_zero():
    # "Missing" is not "registered at epoch": zero would mean a 1970 account,
    # very old, the opposite of the safe verdict.
    perfil = normalize_user_profile({"id": "u1", "type": "normal"})
    assert perfil["registrado_em_ms"] is None


def test_normalize_user_profile_rejeita_sem_id():
    with pytest.raises(WallapopSchemaError):
        normalize_user_profile({"type": "normal"})


def test_normalize_user_stats_contra_fixture_real():
    raw = load("user_stats.json")
    stats = normalize_user_stats(raw)
    # The API returns counters as a list of {"type", "value"}, not an object:
    # `raw["counters"]["sells"]` would raise TypeError.
    assert isinstance(raw["counters"], list)
    assert stats["vendas"] == 0
    assert stats["avaliacoes"] == 0
    assert stats["denuncias"] == 0
    assert stats["nota"] == 0.0


def test_normalize_user_stats_le_contadores_de_um_vendedor_movimentado():
    # shape of a real response from a busy seller
    raw = {
        "counters": [
            {"type": "publish", "value": 25},
            {"type": "buys", "value": 5},
            {"type": "sells", "value": 45},
            {"type": "reviews", "value": 24},
            {"type": "sold", "value": 42},
            {"type": "reports_received", "value": 1},
        ],
        "rating_average": 4.8,
    }
    stats = normalize_user_stats(raw)
    assert stats == {"vendas": 45, "avaliacoes": 24, "denuncias": 1, "nota": 4.8, "raw": raw}


def test_normalize_user_stats_contador_ausente_e_none_nunca_zero():
    # `None` means "the API did not say"; `0` means "never sold". Mixing them up
    # makes the suspicious-seller rule flag someone it never measured.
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
    # Deleted or banned accounts return 404, and that is common. Retrying a 404
    # would spend three times the anti-ban budget for the same final answer.
    client = make_client(cfg, [_Resp(404, {})])
    with pytest.raises(WallapopNotFound):
        client.user_profile("sumido")
    assert len(client._session.calls) == 1


def test_wallapop_not_found_e_um_wallapop_error(cfg):
    # `_fetch_detail_safe` (app/sweeps.py) catches WallapopError and returns None.
    # If 404 stopped being a WallapopError, a deleted item would crash the whole
    # sweep instead of being skipped.
    assert issubclass(WallapopNotFound, WallapopError)
    assert not issubclass(WallapopNotFound, WallapopBlocked)


def test_coordenada_sai_na_busca_e_no_detalhe_de_qualquer_anuncio():
    from app.wallapop.client import normalize_detail, normalize_search_item

    local = {"latitude": 40.42, "longitude": -3.7, "city": "Madrid"}
    busca = normalize_search_item(
        {"id": "a", "title": "iPhone", "price": {"amount": 500.0}, "location": local}
    )
    assert busca["coordenadas"] == {"lat": 40.42, "lon": -3.7}
    attrs = normalize_detail({"id": "a", "location": local})["attrs"]
    assert (attrs["lat"], attrs["lon"]) == (40.42, -3.7)
