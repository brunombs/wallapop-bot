"""Vehicle profile on real listings."""

from dataclasses import replace
from itertools import product

import pytest

from app.ai.analyze import process_pending
from app.ai.extract import build_extraction_prompt
from app.ai.score import compute_reference
from app.models import Analysis, Listing
from app.products import veiculo
from app.products.base import _REGISTRY, get_profile
from tests.factories import make_comparaveis, make_listing, make_search
from tests.fakes import FakePool

BMW_118I_2018_REAL = {
    "id": "bmw000000001",
    "title": "BMW Serie 1 2018",
    "description": (
        "BMW Serie 1 118I, 136 CV, 2018, 81000 km. "
        "Pack M, Blanco Alpinweiss, historial completo y 2 llaves."
    ),
}

PECA_REAL = {
    "id": "rejilla00001",
    "title": "Rejilla antiniebla BMW Serie 1 2017",
    "description": (
        "Rejilla frontal original para faro antiniebla de BMW Serie 1 "
        "ano 2017. Usada pero en perfecto estado. NO SE ENVIA. Precio: 15 euros"
    ),
    "price": 15.0,
}


def _perfil():
    return get_profile("veiculo")


# Changing one of these keys would split stored listings from new comparables.
@pytest.mark.parametrize(
    "dados, esperado",
    [
        (
            {"marca": "BMW", "modelo": "Serie 1", "variante": "118i 2018 gris"},
            ("veiculo_bmw_serie_1_118i_2018", "veiculo_bmw_serie_1"),
        ),
        (
            {"marca": "BMW", "modelo": "serie1", "variante": "116 d 5 puertas 2013"},
            ("veiculo_bmw_serie_1_116d_2013_5", "veiculo_bmw_serie_1"),
        ),
        (
            {"marca": "Volkswagen", "modelo": "Golf", "variante": "1.6 tdi 2018"},
            ("veiculo_volkswagen_golf_1_2018_6_tdi", "veiculo_volkswagen_golf"),
        ),
        (
            {"marca": "Mercedes", "modelo": "Clase A", "variante": "200 cdi 2017"},
            ("veiculo_mercedes_clase_a_200cdi_2017", "veiculo_mercedes_clase_a"),
        ),
        (
            {"marca": "Yamaha", "modelo": "MT 07", "variante": "2015"},
            ("veiculo_yamaha_mt_07_2015", "veiculo_yamaha_mt_07"),
        ),
        ({"modelo": "serie 1"}, (None, "veiculo_serie_1")),
    ],
)
def test_chaves_do_acervo_nao_mudam(dados, esperado):
    assert _perfil().build_keys(dados)[:2] == esperado


def test_prompt_proprio_substitui_a_recusa_de_veiculo_do_generico():
    perfil = _perfil()
    listing = Listing(
        id=BMW_118I_2018_REAL["id"],
        title=BMW_118I_2018_REAL["title"],
        description=BMW_118I_2018_REAL["description"],
        price=18_990.0,
    )

    prompt = build_extraction_prompt(perfil, [listing])

    assert "servico, veiculo e imovel" not in prompt
    assert perfil.prompt_rules in prompt
    assert "rejilla, retrovisor, llanta" in prompt.lower()


def test_duas_grafias_do_mesmo_bmw_convergem_em_motor_e_ano():
    perfil = _perfil()
    primeira = perfil.build_keys({"marca": "BMW", "modelo": "Serie 1", "variante": "118i 2018"})
    segunda = perfil.build_keys({"marca": "BMW", "modelo": "Serie 1", "variante": "2018 118i"})

    assert primeira == segunda
    assert primeira == (
        "veiculo_bmw_serie_1_118i_2018",
        "veiculo_bmw_serie_1",
        [],
    )


def test_sinonimos_nao_repetem_tokens_ao_encontrar_frase_maior_ou_valor():
    perfil = _perfil()
    sinonimos = veiculo._SINONIMOS
    casos = {
        (f"valor antes de {origem}", f"{destino} {origem}") for origem, destino in sinonimos.items()
    }
    casos.update(
        (f"valor depois de {origem}", f"{origem} {destino}")
        for origem, destino in sinonimos.items()
    )
    casos.update(
        (f"prefixo {curta} em {longa}", longa.replace("_", " "))
        for curta, longa in product(sinonimos, repeat=2)
        if longa.startswith(curta + "_")
    )
    casos.update(
        (
            f"valor e {origem} separados pelo ruido {ruido}",
            f"{destino} {ruido} {origem}",
        )
        for origem, destino in sinonimos.items()
        for ruido in sorted(veiculo._RUIDO)
    )
    casos.update(
        (
            f"{origem} e valor separados pelo ruido {ruido}",
            f"{origem} {ruido} {destino}",
        )
        for origem, destino in sinonimos.items()
        for ruido in sorted(veiculo._RUIDO)
    )

    falhas = []
    for origem, frase in sorted(casos):
        _, grossa, _ = perfil.build_keys({"modelo": frase})
        assert grossa is not None, (origem, frase)
        tokens = grossa.removeprefix("veiculo_").split("_")
        repetidos = sorted({token for token in tokens if tokens.count(token) > 1})
        if repetidos:
            falhas.append((origem, frase, grossa, repetidos))

    assert not falhas


@pytest.mark.parametrize(
    "grafia,esperado",
    [
        ("serie 1", "veiculo_bmw_serie_1"),
        ("serie1", "veiculo_bmw_serie_1"),
        ("series 1", "veiculo_bmw_serie_1"),
        ("serie 3", "veiculo_bmw_serie_3"),
        ("serie3", "veiculo_bmw_serie_3"),
    ],
)
def test_grafias_genericas_de_series_convergem(grafia, esperado):
    _, grossa, _ = _perfil().build_keys({"marca": "BMW", "modelo": grafia})

    assert grossa == esperado


@pytest.mark.parametrize("cor", ["gris", "blanco", "negro"])
def test_cor_e_acompanhamento_nao_entram_na_chave(cor):
    perfil = _perfil()
    fina, grossa, assumidas = perfil.build_keys(
        {
            "marca": "BMW",
            "modelo": "Serie 1",
            "variante": f"2018 118i {cor} con libro y dos llaves",
        }
    )

    assert fina == "veiculo_bmw_serie_1_118i_2018"
    assert grossa == "veiculo_bmw_serie_1"
    assert assumidas == []


def test_piso_de_2000_exclui_a_peca_da_mediana(sf, cfg, monkeypatch):
    perfil = _perfil()

    variante = "veiculo_bmw_serie_1_118i_2018"
    with sf() as s:
        busca = make_search(s, profile_key="veiculo", exige_envio=False)
        alvo = make_listing(
            s,
            busca,
            title=BMW_118I_2018_REAL["title"],
            description=BMW_118I_2018_REAL["description"],
            price=11_000.0,
            shipping=False,
        )
        analise = Analysis(
            listing_id=alvo.id,
            trigger="new",
            status="done",
            profile_key="veiculo",
            is_product=True,
            variant_key=variante,
            fallback_key="veiculo_bmw_serie_1",
            condition="bom",
            confidence=1.0,
        )
        s.add(analise)
        make_comparaveis(
            s,
            busca,
            [150.0, 12_000.0, 13_000.0, 14_000.0, 15_000.0],
            variante=variante,
            profile_key="veiculo",
        )

        compute_reference(s, cfg, alvo, analise)
        assert (analise.ref_kind, analise.ref_count, analise.ref_price) == (
            "none",
            4,
            None,
        )

        monkeypatch.setitem(_REGISTRY, "veiculo", replace(perfil, ref_price_floor_eur=10))
        compute_reference(s, cfg, alvo, analise)
        assert (analise.ref_kind, analise.ref_count, analise.ref_price) == (
            "exact",
            5,
            13_000.0,
        )


def test_rejilla_real_de_15_euros_nao_alerta(sf, cfg):
    chamadas = []

    def registrar(*args, **kwargs):
        chamadas.append((args, kwargs))

    with sf() as s:
        busca = make_search(
            s,
            profile_key="veiculo",
            exige_envio=False,
            teto_eur=11_000,
            margem_pct=0,
        )
        listing = make_listing(
            s,
            busca,
            id=PECA_REAL["id"],
            title=PECA_REAL["title"],
            description=PECA_REAL["description"],
            price=PECA_REAL["price"],
            shipping=False,
            detail_fetched=True,
        )
        s.add(
            Analysis(
                listing_id=listing.id,
                trigger="new",
                price_at=listing.price,
                profile_key="veiculo",
            )
        )
        s.commit()

    resposta = {
        "id": PECA_REAL["id"],
        "is_target": False,
        "confidence": 1.0,
        "condition": "pecas",
        "inconsistencies": ["o anuncio vende somente uma rejilla"],
    }
    process_pending(sf, FakePool([[resposta]]), cfg, enqueue=registrar)

    with sf() as s:
        analise = s.query(Analysis).filter_by(listing_id=PECA_REAL["id"]).one()
        assert (analise.status, analise.is_product) == ("skipped", False)
    assert chamadas == []
