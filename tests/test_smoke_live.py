"""Testes contra a API real. Rodar manualmente: pytest -m smoke -q

Valida o contrato da busca direto no fio, sem passar por
`WallapopClient.search_page`, para que o smoke continue enxergando o envelope
cru (caminho dos itens e cursor de paginacao) e nao so o resultado ja
normalizado pelo client.

A migracao para `/api/v3/search/section` foi cancelada: o endpoint novo devolve
HTTP 400 com corpo vazio para todo conjunto de parametros testado, enquanto
`/api/v3/search` entrega pagina cheia, `meta.next_page` e cursor com
`remaining_documents`.
"""
import base64
import json

import pytest

from app.config import Config
from app.wallapop.client import API_SEARCH, WallapopClient, normalize_search_item
from app.wallapop.urlmap import params_for_sweep, search_url_to_params

URL = ("https://es.wallapop.com/search?keywords=iphone+13"
       "&time_filter=today&order_by=newest")


def _extract_items(raw: dict) -> tuple[str | None, list]:
    """Devolve (caminho, itens): aninhado ou achatado, o que vier."""
    section = ((raw.get("data") or {}).get("section")) or {}
    payload = section.get("payload")
    if isinstance(payload, dict) and isinstance(payload.get("items"), list):
        return "data.section.payload.items", payload["items"]
    if isinstance(section.get("items"), list):
        return "data.section.items", section["items"]
    return None, []


def _decode_cursor(token: str) -> dict:
    """Payload do JWT (2o segmento em base64url), sem checar assinatura."""
    corpo = token.split(".")[1]
    corpo += "=" * (-len(corpo) % 4)
    return json.loads(base64.urlsafe_b64decode(corpo))


@pytest.mark.smoke
def test_busca_ao_vivo_pagina_cheia_cursor_e_detalhe():
    cfg = Config(request_delay_min=2.0, request_delay_max=3.0)
    client = WallapopClient(cfg)
    params = params_for_sweep(search_url_to_params(URL), incremental=True)
    assert params["time_filter"] == "today"
    assert params["source"] == "search_box"
    assert params["keywords"] == "iphone 13"

    raw1 = client._request(API_SEARCH, params)
    caminho, itens1 = _extract_items(raw1)
    print(f"[smoke] chaves do envelope: {sorted(raw1)}")
    print(f"[smoke] itens em {caminho}: {len(itens1)}")
    assert caminho, (
        "sem items em data.section.payload.items nem data.section.items; "
        f"envelope={json.dumps(raw1)[:800]}")
    # Pagina cheia sao 40 itens; o piso em 35 absorve flutuacao pequena do
    # estoque do dia sem deixar passar pagina truncada.
    assert len(itens1) >= 35, f"pagina nao veio cheia: {len(itens1)} itens"

    token1 = (raw1.get("meta") or {}).get("next_page") or None
    assert token1, f"sem meta.next_page; meta={raw1.get('meta')}"
    payload = _decode_cursor(token1)
    print(f"[smoke] cursor decodificado: {json.dumps(payload)[:800]}")
    next_page_params = ((payload.get("params") or {})
                        .get("nextPageParams")) or {}
    remaining = (((next_page_params.get("pointers") or {})
                  .get("ORGANIC")) or {}).get("remaining_documents")
    print(f"[smoke] remaining_documents: {remaining!r}")
    assert isinstance(remaining, int) and not isinstance(remaining, bool), (
        "remaining_documents ausente ou nao inteiro em "
        f"params.nextPageParams.pointers.ORGANIC: {next_page_params}")
    assert remaining > 0, f"remaining_documents nao positivo: {remaining}"

    normalizados1 = [normalize_search_item(item) for item in itens1]

    query2 = dict(params)
    query2["next_page"] = token1
    raw2 = client._request(API_SEARCH, query2)
    caminho2, itens2 = _extract_items(raw2)
    print(f"[smoke] pagina 2: itens em {caminho2}: {len(itens2)}")
    assert itens2, "pagina 2 vazia: contrato de paginacao mudou"
    ids1 = {item["id"] for item in normalizados1}
    ids2 = {str(item["id"]) for item in itens2}
    assert ids1.isdisjoint(ids2), "pagina 2 repetiu a pagina 1"

    detail = client.item_detail(normalizados1[0]["id"])
    assert detail["description"] is not None
    assert isinstance(detail["attrs"], dict)
