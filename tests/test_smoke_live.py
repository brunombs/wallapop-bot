"""Testes contra a API real. Rodar manualmente: pytest -m smoke -q"""
import pytest

from app.config import Config
from app.wallapop.client import WallapopClient
from app.wallapop.urlmap import params_for_sweep, search_url_to_params

URL = ("https://es.wallapop.com/search?keywords=iphone+13+pro"
       "&min_sale_price=150&max_sale_price=300&order_by=newest")


@pytest.mark.smoke
def test_busca_paginacao_e_detalhe_ao_vivo():
    cfg = Config(request_delay_min=2.0, request_delay_max=3.0)
    client = WallapopClient(cfg)
    params = params_for_sweep(search_url_to_params(URL), incremental=True)

    page1, token1 = client.search_page(params)
    assert len(page1) > 5, "pagina 1 veio vazia"
    assert token1, "sem token de paginacao"

    page2, _token2 = client.search_page(params, next_page=token1)
    assert page2, "pagina 2 vazia: contrato de paginacao mudou"
    ids1 = {item["id"] for item in page1}
    ids2 = {item["id"] for item in page2}
    assert ids1.isdisjoint(ids2), "pagina 2 repetiu a pagina 1"

    detail = client.item_detail(page1[0]["id"])
    assert detail["description"] is not None
    assert isinstance(detail["attrs"], dict)
