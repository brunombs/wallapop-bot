import json
from pathlib import Path

import pytest

from app.wallapop.client import (
    WallapopBlocked,
    WallapopClient,
    WallapopError,
    WallapopSchemaError,
    normalize_detail,
    normalize_search_item,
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
    assert item["shipping"] == bool((raw.get("shipping") or {}).get("item_is_shippable"))


def test_normalize_search_item_rejeita_sem_campos():
    with pytest.raises(WallapopSchemaError):
        normalize_search_item({"title": "sem id nem preco"})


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
        self.calls.append({"url": url, "params": dict(params or {})})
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
