"""Quando os resultados da busca acabam, o Wallapop emenda os "parecidos"
(`similar_items_search_results`). Em 26/11/2026 duas baselines seguiram o
`next_page` para dentro deles e coletaram ~27 mil acessorios cada."""
import copy

import pytest

from app.wallapop.client import WallapopClient
from tests.test_client import load

ORGANICA = "organic_search_results"
PARECIDOS = "similar_items_search_results"


def _cliente(cfg, secao, proxima):
    bruto = copy.deepcopy(load("search_page_full.json"))
    bruto["data"]["section"]["type"] = secao
    bruto["meta"] = {"next_page": "token", "next_section_type": proxima}
    cliente = WallapopClient(cfg)
    cliente._request = lambda url, params: bruto
    return cliente


def test_pagina_organica_segue_para_a_proxima(cfg):
    itens, token = _cliente(cfg, ORGANICA, ORGANICA).search_page({})
    assert itens and token == "token"


def test_ultima_pagina_da_busca_nao_aponta_para_os_parecidos(cfg):
    itens, token = _cliente(cfg, ORGANICA, PARECIDOS).search_page({})
    assert itens and token is None


def test_pagina_de_parecidos_nao_traz_anuncio_nenhum(cfg):
    # retomada de um cursor gravado ja dentro deles: encerra a varredura
    itens, token = _cliente(cfg, PARECIDOS, PARECIDOS).search_page({}, "salvo")
    assert (itens, token) == ([], None)


@pytest.mark.parametrize("secao, proxima", [
    (None, None), ("secao_nova", "outra_nova")])
def test_secao_ausente_ou_desconhecida_nao_corta_a_busca(cfg, secao, proxima):
    # cortar por engano marcaria como vendido o que esta nas paginas seguintes
    itens, token = _cliente(cfg, secao, proxima).search_page({})
    assert itens and token == "token"
