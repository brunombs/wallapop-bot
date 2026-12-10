"""Tests against the real API. Run manually: pytest -m smoke -q

Uses the production `WallapopClient.search_page` and cursor decoding, so the
smoke test breaks when production would.
"""

import json

import pytest

from app.config import Config
from app.wallapop import cursor
from app.wallapop.client import WallapopClient
from app.wallapop.urlmap import params_for_sweep, search_url_to_params

URL = "https://es.wallapop.com/search?keywords=iphone+13&time_filter=today&order_by=newest"


@pytest.mark.smoke
def test_busca_ao_vivo_pagina_cheia_cursor_e_detalhe():
    cfg = Config(request_delay_min=2.0, request_delay_max=3.0)
    client = WallapopClient(cfg)
    params = params_for_sweep(search_url_to_params(URL), incremental=True)
    assert params["time_filter"] == "today"
    assert params["source"] == "search_box"
    assert params["keywords"] == "iphone 13"

    page1, token1 = client.search_page(params)
    print(f"[smoke] itens normalizados na pagina 1: {len(page1)}")
    # A full page has 40 items; 35 absorbs stock fluctuation.
    assert len(page1) >= 35, f"pagina nao veio cheia: {len(page1)} itens"
    assert token1, "sem token de paginacao (meta.next_page)"

    payload = cursor.decode(token1)
    assert payload is not None, f"cursor nao decodificou: {token1[:80]!r}"
    print(f"[smoke] cursor decodificado: {json.dumps(payload)[:800]}")
    remaining = cursor.remaining_documents(token1)
    print(
        f"[smoke] remaining_documents: {remaining!r} | items_count: {cursor.items_count(token1)!r}"
    )
    assert isinstance(remaining, int) and not isinstance(remaining, bool), (
        "remaining_documents ausente ou nao inteiro em "
        f"params.nextPageParams.pointers.ORGANIC: "
        f"{(payload.get('params') or {}).get('nextPageParams')}"
    )
    assert remaining > 0, f"remaining_documents nao positivo: {remaining}"

    page2, _token2 = client.search_page(params, next_page=token1)
    print(f"[smoke] itens normalizados na pagina 2: {len(page2)}")
    assert page2, "pagina 2 vazia: contrato de paginacao mudou"
    ids1 = {item["id"] for item in page1}
    ids2 = {item["id"] for item in page2}
    assert ids1.isdisjoint(ids2), "pagina 2 repetiu a pagina 1"

    detail = client.item_detail(page1[0]["id"])
    assert detail["description"] is not None
    assert isinstance(detail["attrs"], dict)
