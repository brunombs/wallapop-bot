"""Regression tests for profile normalization, corroboration and vehicle facts."""

from __future__ import annotations

from datetime import UTC, datetime

from app.products import get_profile
from app.products.canon import negado_perto
from app.products.ipad import _normalize_model as normalize_ipad
from app.products.macbook import _num_evidence
from app.products.saude import saude
from app.veiculo_fatos import ITV_EM_VIGOR, _fatos_do_texto, fatos
from tests.factories import make_listing, make_search


def test_macbook_corrobora_ssd_4tb_e_8tb():
    assert _num_evidence(4096, "macbook pro m4 max 4tb", "", is_ssd=True) == 4096
    assert _num_evidence(4000, "macbook pro m4 max 4 tb", "", is_ssd=True) == 4096
    assert _num_evidence(8192, "macbook pro 8tb ssd", "", is_ssd=True) == 8192


def test_macbook_num_evidence_rejeita_valores_invalidos():
    assert _num_evidence(float("inf"), "macbook 512gb", "", is_ssd=True) is None
    assert _num_evidence(float("nan"), "macbook 512gb", "", is_ssd=True) is None
    assert _num_evidence(True, "macbook 1gb", "", is_ssd=False) is None
    assert _num_evidence(-16, "macbook 16gb", "", is_ssd=False) is None


def test_ipad_ignora_polegadas_com_aspas_no_modelo():
    assert normalize_ipad('iPad Air 11" 2024') is None
    assert normalize_ipad('iPad Air 11" M2') == "ipad_air_6"
    assert normalize_ipad("iPad Air 13'' M3") == "ipad_air_7"
    assert normalize_ipad('iPad Pro 12.9" M2') == "ipad_pro_m2"
    assert normalize_ipad('"iPad 11"') == "ipad_11"


def test_motor_preserva_variante_com_token_gen_no_meio():
    perfil = get_profile("generico")
    fina, grossa, _ = perfil.build_keys(
        {"marca": "Apple", "modelo": "AirPods Pro", "variante": "2da gen 256gb"}
    )
    assert grossa == "gen_apple_airpods_pro"
    assert fina is not None
    assert "256gb" in fina


def test_denied_spec_detecta_segunda_negacao_na_mesma_frase():
    texto = (
        "acessorio citado nao existe na caixa original; "
        "alem disso o iphone 17 pro nao foi lancado ainda"
    )
    pos = texto.index("17 pro")
    assert negado_perto(texto, pos, pos + len("17 pro"))

    iphone = get_profile("iphone")
    assert (
        iphone.denied_spec(
            {
                "is_target": False,
                "model": "iPhone 17 Pro",
                "inconsistencies": [texto],
            }
        )
        == "iphone_17_pro"
    )


def test_itv_em_vigor_usa_ano_dinamico():
    ano_atual = datetime.now(UTC).year
    assert ITV_EM_VIGOR in fatos("Coche", f"ITV hasta {ano_atual + 1}")
    assert ITV_EM_VIGOR in _fatos_do_texto("itv 2045", ano_atual=2045)
    assert ITV_EM_VIGOR not in _fatos_do_texto("itv 2024", ano_atual=2026)


def test_saude_inicializa_sem_palavra_quando_ha_so_coletados(sf):
    with sf() as session:
        busca = make_search(session, name="iPhone", profile_key="iphone")
        make_listing(session, busca, title="iPhone 15", price=500.0)
        session.commit()

        resumo = saude(session)
        assert resumo["iphone"]["coletados"] == 1
        assert resumo["iphone"]["sem_palavra"] == 0
