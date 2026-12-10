"""Trava da palavra do produto no titulo (onda 2, 22/11/2026).

Os titulos vem do banco de producao: os que seguem sao produtos reais (alguns
com erro de digitacao), os cortados sao o que a IA recusou como "nao e o
produto" depois de pagar detalhe e chamada.
"""

import pytest

from app.models import Analysis
from app.products import get_profile
from app.products.base import sem_palavra_do_produto
from app.sweeps import VEREDITO_SEM_PALAVRA, run_incremental
from tests.factories import make_search
from tests.fakes import FakeWallapopClient, detail, item

SEGUEM = {
    "iphone": [
        "iPhone 13 mini 128GB",
        "IPONE 12 nuevo 64 gb",
        "ihpone 14 pro max",
        "Ifone 13",
        "16 Pro Max",
        "Phone 16 pro",
        "Apple 12 pro de 128gb",
        "Móvil iPhone 15",
    ],
    "macbook": [
        "MacBook Air M1",
        "MACKBOOK NEO 13",
        "Mcbook Pro 13,3 2022",
        "MACBOOCK PRO 13-M1 2020",
        "Mac Book Pro 14",
    ],
    "watch": [
        "Apple Watch Series 10",
        "Apple wach ultra 2",
        "APPLE WACTH SE",
        "Apple whatch 7",
        "Apple warch 6 gps",
        "Ultra 2 49mm",
        "Reloj Apple",
    ],
    "rayban": ["Ray-Ban Meta Gen 2", "Gafas rayban meta", "Meta Wayfarer"],
    "ipad": ["iPad Air M2", "I-Pad 10"],
}
CORTADOS = {
    "iphone": ["XIAOMI 12 PRO 256GB GRAY", "Samsung Galaxy S23", "Funda móvil"],
    "macbook": ["Portátil HP 15s i7", "Lenovo ThinkPad"],
    "watch": ["Garmin Fenix 7", "Pulsera fitness"],
    "rayban": ["Gafas de sol Oakley"],
    "ipad": ["Samsung Galaxy Tab S9"],
}


@pytest.mark.parametrize("perfil,titulo", [(p, t) for p, ts in SEGUEM.items() for t in ts])
def test_titulo_com_o_produto_segue(perfil, titulo):
    assert sem_palavra_do_produto(get_profile(perfil), titulo) is False


@pytest.mark.parametrize("perfil,titulo", [(p, t) for p, ts in CORTADOS.items() for t in ts])
def test_titulo_sem_o_produto_e_cortado(perfil, titulo):
    assert sem_palavra_do_produto(get_profile(perfil), titulo) is True


def test_generico_nao_tem_a_trava():
    assert sem_palavra_do_produto(get_profile("generico"), "qualquer coisa") is False


def test_corte_nao_gasta_detalhe_nem_ia(sf, cfg):
    with sf() as s:
        search_id = make_search(s, profile_key="iphone").id
        s.commit()
    client = FakeWallapopClient(
        pages=[
            [item("xiaomi", title="XIAOMI 12 PRO 256GB"), item("iph", title="iPhone 13 Pro 128GB")]
        ],
        details={"xiaomi": detail("xiaomi"), "iph": detail("iph")},
    )
    run_incremental(sf, client, search_id, cfg)
    with sf() as s:
        xiaomi = s.query(Analysis).filter_by(listing_id="xiaomi").one()
        assert (xiaomi.status, xiaomi.verdict) == ("skipped", VEREDITO_SEM_PALAVRA)
        assert s.query(Analysis).filter_by(listing_id="iph").one().status == "pending"
    assert "xiaomi" not in client.detail_calls
