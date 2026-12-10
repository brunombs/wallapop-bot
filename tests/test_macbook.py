"""MacBook profile tests (`app/products/macbook.py`): Apple Silicon only.

Intel is recognized and skipped silently, future M generations are accepted by
rule, and anything else raises the incomplete-catalog warning.
"""

import subprocess
import sys
from pathlib import Path

import pytest

from app.products.base import get_profile
from app.products.macbook import (
    _BASE_CONFIG,
    _GERACAO_MAX_CONHECIDA,
    _GRAVE_RX,
    _PROMPT_RULES,
    APPLE_CHIPS,
    CHIP_CONFIGS,
    CHIP_YEAR,
    FAMILIES,
    PROFILE,
    _corroborate,
    _denied_spec,
    _frase_chips_reais,
    _out_of_scope,
    _score_penalty,
    _unknown_spec,
    base_config,
    build_fallback_key,
    build_variant_key,
    config_valida,
    familia_valida,
    is_ambiguous,
    normalize_chip,
    variant_label,
)

RAIZ = Path(__file__).resolve().parents[1]

MACBOOK = get_profile("macbook")


def _chave(data, strong, weak=""):
    """From the LLM payload to the key, through corroboration."""
    eff, ev = _corroborate(data, strong, weak)
    chave, _ = _build_variant(eff)
    return chave, ev


def _build_variant(eff):
    return build_variant_key(
        eff.get("family"), eff.get("chip"), eff.get("ram_gb"), eff.get("ssd_gb")
    )


class TestRegistro:
    def test_perfil_se_apresenta_como_macbook(self):
        assert PROFILE.key == "macbook"
        assert PROFILE.display_name == "MacBook"
        assert PROFILE.noun == "MacBook"

    def test_preco_de_referencia_tem_piso_de_150_euros(self):
        # No real Apple Silicon MacBook sells under 150 EUR; below that the price
        # is symbolic ("escribeme").
        assert PROFILE.ref_price_floor_eur == 150

    def test_spec_props_do_wallapop(self):
        assert PROFILE.spec_props == ("brand", "model", "storage_capacity", "condition")

    def test_importar_o_pacote_basta_para_registrar(self):
        codigo = "import app.products as p; print(p.get_profile('macbook').key)"
        r = subprocess.run([sys.executable, "-c", codigo], cwd=RAIZ, capture_output=True, text=True)
        assert r.returncode == 0, r.stderr
        assert r.stdout.strip() == "macbook"

    def test_hooks_ligados_no_perfil(self):
        assert PROFILE.corroborate is not None
        assert PROFILE.grave_defect_rx is not None
        assert PROFILE.unknown_spec({"chip": "snapdragon"}) is not None
        assert PROFILE.out_of_scope("macbook pro 2019 i5") is True
        assert PROFILE.score_penalty({"battery_cycles": 900}) == -8.0

    def test_sem_ambiguidade_neste_catalogo(self):
        assert PROFILE.is_ambiguous("air_m1_13pol_8_256") is False
        assert PROFILE.is_ambiguous(None) is False
        assert is_ambiguous("qualquer_coisa_intel_na") is False


class TestCatalogoCoerente:
    def test_todo_chip_tem_ano_e_nenhum_ano_sobrando(self):
        # Without a year the prompt would silently omit the chip.
        assert set(APPLE_CHIPS) == set(CHIP_YEAR)

    def test_todo_chip_tem_configs(self):
        assert set(APPLE_CHIPS) == set(CHIP_CONFIGS)

    @pytest.mark.parametrize("chip", sorted(CHIP_CONFIGS))
    def test_config_base_existe_de_verdade(self, chip):
        # A wrong base config invents a variant that Apple does not sell.
        ram, ssd = base_config(chip)
        ram_ok, ssd_ok = config_valida(chip, ram, ssd)
        assert ram_ok, f"{chip}: RAM base {ram}GB nao esta em CHIP_CONFIGS"
        assert ssd_ok, f"{chip}: SSD base {ssd}GB nao esta em CHIP_CONFIGS"

    def test_ultra_e_intel_fora_do_catalogo(self):
        assert "m1_ultra" not in APPLE_CHIPS
        assert "intel" not in APPLE_CHIPS

    def test_limites_que_ja_causaram_variante_fantasma(self):
        rams_m1, ssds_m1 = CHIP_CONFIGS["m1"]
        assert rams_m1 == {8, 16}, "M1 nunca teve 2, 4, 32 nem 64GB"
        assert 128 not in ssds_m1, "128GB de SSD nao e config do M1"
        rams_neo, _ = CHIP_CONFIGS["a18_pro"]
        assert rams_neo == {8}, "o Neo so existe com 8GB"


class TestNormalizeChip:
    @pytest.mark.parametrize(
        "entrada,esperado",
        [
            ("m1", "m1"),
            ("M1 Pro", "m1_pro"),
            ("m5-max", "m5_max"),
            ("apple_m2", "m2"),
            ("a18", "a18_pro"),
            ("a18pro", "a18_pro"),
            ("A18 Pro", "a18_pro"),
        ],
    )
    def test_grafias_de_chip_conhecido(self, entrada, esperado):
        assert normalize_chip(entrada) == esperado

    @pytest.mark.parametrize(
        "futuro", ["m6", "m6_pro", "m6_max", "M7 Pro", "m10", "m10_max", "m12"]
    )
    def test_chip_futuro_e_aceito_como_real(self, futuro):
        # m6 and later match the future rule with no catalog change.
        assert normalize_chip(futuro) is not None
        assert normalize_chip(futuro) != "intel"

    @pytest.mark.parametrize("intel", ["intel", "i5", "i7", "core i5", "core 2 duo"])
    def test_intel_e_reconhecido_para_a_refutacao(self, intel):
        assert normalize_chip(intel) == "intel"

    @pytest.mark.parametrize("lixo", ["ryzen", "snapdragon", "", None, "m1_ultra"])
    def test_o_que_nao_e_chip_do_catalogo(self, lixo):
        assert normalize_chip(lixo) is None


class TestBaseConfig:
    @pytest.mark.parametrize(
        "chip,base",
        [
            ("m1", (8, 256)),
            ("m4", (16, 256)),
            ("m5", (16, 512)),
            ("m3_pro", (18, 512)),
            ("m5_pro", (24, 1024)),
            ("m5_max", (36, 2048)),
            ("a18_pro", (8, 256)),
        ],
    )
    def test_base_de_chip_conhecido(self, chip, base):
        assert base_config(chip) == base

    def test_chip_futuro_herda_a_base_da_ultima_geracao(self):
        # m6 inherits from m5, m6_pro from m5_pro, m6_max from m5_max.
        ultima = f"m{_GERACAO_MAX_CONHECIDA}"
        assert base_config("m6") == _BASE_CONFIG[ultima]
        assert base_config("m6_pro") == _BASE_CONFIG[f"{ultima}_pro"]
        assert base_config("m6_max") == _BASE_CONFIG[f"{ultima}_max"]
        assert base_config("m12") == _BASE_CONFIG[ultima]


class TestChaves:
    def test_variante_completa_gera_chave_sem_nada_assumido(self):
        vk, fb, assumed = MACBOOK.build_keys(
            {"family": "air", "chip": "m1", "ram_gb": 8, "ssd_gb": 256}
        )
        assert vk == "air_m1_13pol_8_256"
        assert fb == "air_m1"
        assert assumed == []

    def test_sem_specs_assume_a_config_base(self):
        vk, _, assumed = MACBOOK.build_keys({"family": "air", "chip": "m1"})
        assert vk == "air_m1_13pol_8_256"
        assert assumed == ["RAM", "armazenamento"]

    def test_chip_futuro_vira_chave_completa(self):
        vk, fb, _ = MACBOOK.build_keys({"family": "pro", "chip": "m6_pro"})
        assert vk == "pro_m6_pro_14pol_24_1024"
        assert fb == "pro_m6_pro"

    def test_intel_fica_sem_chave_de_proposito(self):
        assert MACBOOK.build_keys(
            {"family": "pro", "chip": "intel", "ram_gb": 8, "ssd_gb": 256}
        ) == (None, None, [])

    def test_sem_familia_ou_sem_chip_nao_ha_chave(self):
        assert MACBOOK.build_keys({"chip": "m1"})[0] is None
        assert MACBOOK.build_keys({"family": "air"})[0] is None
        assert MACBOOK.build_keys({"family": "ultrabook", "chip": "m1"})[0] is None

    def test_fallback_sem_chip_apple_e_nulo(self):
        assert build_fallback_key("pro", "intel") is None
        assert build_fallback_key("pro", None) is None
        assert build_fallback_key("nao_familia", "m1") is None


class TestPolegadaNaChave:
    """The 14" and 16" M1 Pro must not share a key (and a median)."""

    def test_polegada_declarada_entra_na_chave(self):
        chave, _ = build_variant_key("pro", "m1_pro", 16, 512, screen_inches=16)
        assert chave == "pro_m1_pro_16pol_16_512"

    def test_14_e_16_deixam_de_dividir_a_mediana(self):
        c14, _ = build_variant_key("pro", "m1_pro", 16, 512, screen_inches=14)
        c16, _ = build_variant_key("pro", "m1_pro", 16, 512, screen_inches=16)
        assert c14 != c16

    def test_sem_declaracao_cai_na_polegada_base_da_familia(self):
        """The base size is the cheapest one (14" Pro, 13" Air), like RAM and SSD."""
        assert build_variant_key("pro", "m1_pro", 16, 512)[0] == "pro_m1_pro_14pol_16_512"
        assert build_variant_key("air", "m1", 8, 256)[0] == "air_m1_13pol_8_256"

    def test_polegada_assumida_nao_entra_em_assumed(self):
        """`assumed` costs score points and screen size is rarely declared."""
        _, assumed = build_variant_key("pro", "m1_pro", 16, 512)
        assert assumed == []

    def test_polegada_absurda_cai_na_base_em_vez_de_virar_chave(self):
        """An impossible size is bad data, so it falls back to the base."""
        assert (
            build_variant_key("pro", "m1_pro", 16, 512, screen_inches=99)[0]
            == "pro_m1_pro_14pol_16_512"
        )

    def test_rotulo_humano_mostra_a_polegada(self):
        assert (
            variant_label("pro_m1_pro_14pol_16_512") == 'MacBook Pro M1 Pro (2021) 14" 16GB/512GB'
        )


class TestLabel:
    def test_chave_vira_rotulo_com_ano_e_memoria(self):
        assert variant_label("air_m1_8_256") == "MacBook Air M1 (2020) 8GB/256GB"
        assert variant_label("pro_m3_max_36_1024") == "MacBook Pro M3 Max (2023) 36GB/1024GB"
        assert variant_label("neo_a18_pro_8_256") == "MacBook Neo A18 Pro (2026) 8GB/256GB"

    def test_chip_futuro_sem_ano_conhecido(self):
        assert variant_label("pro_m6_16_512") == "MacBook Pro M6 16GB/512GB"

    def test_chave_grossa_vira_rotulo_sem_memoria(self):
        assert variant_label("air_m1") == "MacBook Air M1 (2020)"

    def test_sem_chave_o_rotulo_diz_nao_identificado(self):
        assert "identificado" in variant_label(None)


class TestCorroboracaoDeSpecs:
    def test_ram_sem_eco_cai_para_a_base(self):
        chave, _ = _chave(
            {"family": "air", "chip": "m1", "ram_gb": 64, "ssd_gb": 256},
            "macbook air m1 impecable 256gb",
        )
        assert chave == "air_m1_13pol_8_256"

    def test_ram_impossivel_cai_para_a_base_com_registro(self):
        # 64GB has textual evidence, but the M1 only shipped with 8 or 16.
        chave, ev = _chave(
            {"family": "air", "chip": "m1", "ram_gb": 64, "ssd_gb": 256},
            "macbook air m1 64gb ram 256gb",
        )
        assert chave == "air_m1_13pol_8_256"
        assert ev.get("ram_gb_impossivel") == 64

    def test_ssd_impossivel_para_o_chip(self):
        # M5 Max starts at 2TB.
        chave, _ = _chave(
            {"family": "pro", "chip": "m5_max", "ram_gb": 36, "ssd_gb": 512},
            "macbook pro m5 max 36gb 512gb",
        )
        assert chave == "pro_m5_max_14pol_36_2048"

    def test_nao_arredonda_para_o_mais_proximo(self):
        chave, _ = _chave(
            {"family": "air", "chip": "m1", "ram_gb": 12, "ssd_gb": 256},
            "macbook air m1 12gb 256gb",
        )
        assert chave == "air_m1_13pol_8_256", "12GB nao vira 16GB, vira a base"

    def test_snap_de_ssd_do_llm(self):
        # The LLM returns 1000 for "1TB": without snapping, 1000 and 1024 would be
        # different variants.
        chave, _ = _chave(
            {"family": "air", "chip": "m3", "ram_gb": 16, "ssd_gb": 1000},
            "macbook air m3 16gb 1tb",
        )
        assert chave == "air_m3_13pol_16_1024"
        chave, _ = _chave(
            {"family": "air", "chip": "m1", "ram_gb": 8, "ssd_gb": 500},
            "macbook air m1 8gb 512gb",
        )
        assert chave == "air_m1_13pol_8_512"

    def test_config_legitima_passa_intacta(self):
        for data, strong, esperado in [
            (
                {"family": "air", "chip": "m1", "ram_gb": 16, "ssd_gb": 512},
                "macbook air m1 16gb 512gb",
                "air_m1_13pol_16_512",
            ),
            (
                {"family": "pro", "chip": "m3_max", "ram_gb": 36, "ssd_gb": 1024},
                "macbook pro m3 max 36gb 1tb",
                "pro_m3_max_14pol_36_1024",
            ),
            (
                {"family": "pro", "chip": "m3_pro", "ram_gb": 18, "ssd_gb": 512},
                "macbook pro m3 pro 18gb 512gb",
                "pro_m3_pro_14pol_18_512",
            ),
        ]:
            assert _chave(data, strong)[0] == esperado

    def test_sufixo_sem_eco_degrada_para_o_chip_base(self):
        # "M1 Pro" claimed with only "M1" in the text stays M1, the cheaper variant.
        chave, _ = _chave(
            {"family": "pro", "chip": "m1_pro", "ram_gb": 16, "ssd_gb": 512},
            "macbook pro m1 16gb 512gb",
        )
        assert chave == "pro_m1_13pol_16_512", 'M1 comum no Pro so teve 13"'

    def test_familia_pro_sem_eco_vira_air(self):
        chave, ev = _chave(
            {"family": "pro", "chip": "m2", "ram_gb": 8, "ssd_gb": 256},
            "portatil apple m2 8gb 256gb",
        )
        assert chave == "air_m2_13pol_8_256"
        assert ev.get("family") == "none"

    @pytest.mark.parametrize(
        "strong, ssd",
        [
            ("macbook air m1. lo vendo por 512 euros", 512),
            ("macbook air m1, precio 512€", 512),
            ("macbook air m1 en perfecto estado, 512 eur", 512),
            ("macbook air m1, lo dejo en 512", 512),
            ("macbook air m1, precio: 512", 512),
            ("macbook air m1, precio 1024 euros", 1024),
        ],
    )
    def test_numero_de_preco_nao_prova_ssd(self, strong, ssd):
        """256, 512 and 1024 are plausible prices, so a bare number proves no SSD."""
        eff, ev = _corroborate(
            {"family": "air", "chip": "m1", "ram_gb": 8, "ssd_gb": ssd}, strong, ""
        )
        assert eff["ssd_gb"] is None
        assert ev["ssd_gb"] == "none"
        assert _build_variant(eff)[0] == "air_m1_13pol_8_256"  # base config, not the price

    @pytest.mark.parametrize(
        "strong",
        [
            "macbook air m1 8gb 512gb",
            "macbook air m1 8/512",
            "macbook air m1, ssd de 512 impecable",
            "macbook air m1 512 gb",
        ],
    )
    def test_o_eco_legitimo_de_ssd_continua_valendo(self, strong):
        chave, _ev = _chave({"family": "air", "chip": "m1", "ram_gb": 8, "ssd_gb": 512}, strong)
        assert chave == "air_m1_13pol_8_512"


class TestIntelRefutado:
    """Intel evidence yields no key, never an Intel key."""

    @pytest.mark.parametrize(
        "titulo",
        [
            "macbook air 2017 i5 buen estado",
            "macbook air core i5 128gb",
            "macbook air 2019 intel",
        ],
    )
    def test_chip_so_no_campo_com_texto_intel_fica_sem_chave(self, titulo):
        chave, ev = _chave(
            {"family": "air", "chip": "m1", "ram_gb": 8, "ssd_gb": 256},
            titulo,
            "m1 8 gb 256 gb",
        )
        assert chave is None
        assert ev.get("chip_refutado") == "m1"

    def test_titulo_mentiroso_com_intel_explicito_fica_sem_chave(self):
        # The i5 in the same text beats the m1 echo in the title.
        chave, ev = _chave(
            {"family": "air", "chip": "m1", "ram_gb": 8, "ssd_gb": 256},
            "macbook air m1 2015 core i5 8gb 256gb",
        )
        assert chave is None
        assert ev.get("chip_refutado") == "m1"

    def test_ncore_nao_dispara_intel(self):
        # "10-core CPU" is how Apple describes Apple Silicon, not an Intel Core.
        chave, ev = _chave(
            {"family": "air", "chip": "m5", "ram_gb": 16, "ssd_gb": 512},
            "macbook air m5 precintado 16gb 512gb 10-core cpu 8-core gpu",
        )
        assert chave == "air_m5_13pol_16_512"
        assert ev.get("chip_refutado") is None

    def test_ano_antigo_sozinho_nao_refuta_chip_com_eco(self):
        # A year alone ("garantia hasta 2020") must not reject a valid listing.
        chave, ev = _chave(
            {"family": "air", "chip": "m1", "ram_gb": 8, "ssd_gb": 256},
            "macbook air m1 2015 8gb 256gb",
        )
        assert chave == "air_m1_13pol_8_256"
        assert ev.get("chip_refutado") is None

    def test_ano_antigo_refuta_chip_que_so_o_campo_alega(self):
        chave, ev = _chave(
            {"family": "air", "chip": "m1", "ram_gb": 8, "ssd_gb": 256},
            "macbook air 2019 8gb 256gb",
            "m1",
        )
        assert chave is None
        assert ev.get("chip_refutado") == "m1"

    def test_intel_corroborado_fica_intel_e_sem_chave(self):
        # Text confirms "intel": the effective chip keeps it and no key is built.
        eff, ev = _corroborate(
            {"family": "pro", "chip": "intel", "ram_gb": 8, "ssd_gb": 256},
            "macbook pro 2015 intel core i5 8gb 256gb",
            "",
        )
        assert eff.get("chip") == "intel"
        assert ev.get("chip") == "text"
        assert MACBOOK.build_keys(eff) == (None, None, [])

    def test_intel_sem_eco_nenhum_cai(self):
        eff, ev = _corroborate(
            {"family": "pro", "chip": "intel", "ram_gb": 8, "ssd_gb": 256},
            "macbook pro plateado",
            "",
        )
        assert eff.get("chip") is None
        assert ev.get("chip") == "none"


class TestNeo:
    def test_neo_no_texto_preenche_o_chip(self):
        # "neo" alone proves the chip, since the Neo only ships with the A18 Pro.
        chave, ev = _chave(
            {"family": "neo", "ram_gb": None, "ssd_gb": 256},
            "macbook neo 256gb precintado",
        )
        assert chave == "neo_a18_pro_13pol_8_256"
        assert ev.get("chip") == "text"

    def test_neo_com_m_series_e_contradicao(self):
        # There is no Neo with M4: no key is better than an invented variant.
        chave, ev = _chave(
            {"family": "neo", "chip": "m4", "ram_gb": 16, "ssd_gb": 256},
            "macbook neo m4 16gb 256gb",
        )
        assert chave is None
        assert ev.get("family") == "none"

    def test_neo_com_a18_sem_pro_no_texto_ganha_chave(self):
        # "A18" without "Pro" only exists in the Neo, so the alias must map it back
        # to a18_pro instead of reading a contradiction.
        chave, ev = _chave(
            {"family": "neo", "chip": "a18_pro", "ram_gb": None, "ssd_gb": 256},
            "macbook neo a18 256gb precintado",
        )
        assert chave == "neo_a18_pro_13pol_8_256"
        assert ev.get("chip") == "text"

    def test_neo_chip_a18_do_llm_com_specs(self):
        chave, _ = _chave(
            {"family": "neo", "chip": "a18", "ram_gb": 8, "ssd_gb": 512},
            "macbook neo chip a18 8gb 512gb",
        )
        assert chave == "neo_a18_pro_13pol_8_512"

    def test_ram_impossivel_do_neo_cai_para_8(self):
        chave, _ = _chave(
            {"family": "neo", "chip": "a18_pro", "ram_gb": 16, "ssd_gb": 256},
            "macbook neo 16gb 256gb",
        )
        assert chave == "neo_a18_pro_13pol_8_256"


class TestFamiliaValida:
    def test_air_com_chip_max_fica_sem_chave(self):
        chave, _ = _chave(
            {"family": "air", "chip": "m1_max", "ram_gb": 64, "ssd_gb": 1024},
            "macbook air m1 max 64gb 1tb",
        )
        assert chave is None, "air_m1_max nao e produto, e contradicao"

    def test_pro_com_chip_max_continua_valendo(self):
        chave, _ = _chave(
            {"family": "pro", "chip": "m1_max", "ram_gb": 64, "ssd_gb": 1024},
            "macbook pro m1 max 64gb 1tb",
        )
        assert chave == "pro_m1_max_14pol_64_1024"

    @pytest.mark.parametrize("familia", sorted(FAMILIES))
    def test_ultra_recusado_em_qualquer_familia(self, familia):
        # Ultra chips never shipped in a notebook.
        assert not familia_valida("m1_ultra", familia)

    def test_a18_pro_so_no_neo_e_neo_so_com_a18_pro(self):
        assert familia_valida("a18_pro", "neo")
        assert not familia_valida("a18_pro", "air")
        assert not familia_valida("m4", "neo")

    def test_chip_base_vale_em_air_e_pro(self):
        for fam in ("air", "pro"):
            assert familia_valida("m1", fam)
            assert familia_valida("m6", fam)

    def test_sufixo_futuro_continua_exigindo_pro(self):
        assert familia_valida("m6_max", "pro")
        assert not familia_valida("m6_max", "air")


class TestForaDeEscopoPeloTitulo:
    @pytest.mark.parametrize(
        "titulo",
        [
            "Macbook 2015 i5",
            "macbook pro 2019",
            "MacBook Air core i7 8gb",
            "macbook intel 2012",
            "macbook white 2009",
            "macbook blanco funciona",
        ],
    )
    def test_titulo_explicito_de_mac_antigo_pula(self, titulo):
        assert _out_of_scope(titulo) is True

    @pytest.mark.parametrize(
        "titulo",
        [
            "MacBook Air M1 blanco",
            "MacBook Air M1 8gb 256gb",
            "macbook pro m1 pro 2021",
            "MacBook Neo precintado",
            "macbook m6 nuevo",
            "MacBook Air 2022 como nuevo",
        ],
    )
    def test_modelo_no_escopo_segue(self, titulo):
        # "blanco" next to M1 is a color, not the old polycarbonate MacBook.
        assert _out_of_scope(titulo) is False

    @pytest.mark.parametrize("titulo", ["macbook air", "portatil apple", "MacBook con cargador"])
    def test_titulo_sem_sinal_segue_o_caminho_normal(self, titulo):
        # When in doubt, spend the request: cheaper than losing the deal.
        assert _out_of_scope(titulo) is False

    def test_titulo_vazio_nao_fica_fora_do_escopo(self):
        assert _out_of_scope("") is False
        assert _out_of_scope(None) is False

    @pytest.mark.parametrize(
        "titulo",
        [
            "MacBook Air 2020",
            "Macbook air 2020 como nuevo",
            "MacBook Air 13 2020",
            "macbook pro 2020 con caja",
        ],
    )
    def test_2020_sozinho_nao_pula(self, titulo):
        """The M1 Air launched in 2020, so the year alone must not skip a listing."""
        assert _out_of_scope(titulo) is False

    def test_2020_com_sinal_intel_explicito_continua_pulando(self):
        assert _out_of_scope("MacBook Air 2020 core i5") is True
        assert _out_of_scope("macbook pro 2020 intel") is True

    def test_air_2020_intel_morre_na_corroboracao_e_nao_na_porta(self):
        """The year still refutes inside corroboration.

        A chip claimed only in the structured field plus 2020 in the text yields no
        key, so an Intel Air never enters the M1 median.
        """
        eff, ev = _corroborate({"family": "air", "chip": "m1"}, "macbook air 13 2020", "m1")
        assert eff["chip"] is None
        assert ev["chip_refutado"] == "m1"
        assert _build_variant(eff)[0] is None


class TestChipSoNoCampoEstruturado:
    def test_sem_pista_de_intel_o_chip_fica_com_confianca_limitada(self):
        eff, ev = _corroborate({"family": "air", "chip": "m1"}, "macbook air 13", "m1")
        assert eff["chip"] == "m1"
        assert ev["confidence_cap"] == 0.4
        assert "chip_refutado" not in ev

    def test_configuracao_impossivel_derruba_o_chip(self):
        data = {"family": "air", "chip": "m1", "ram_gb": 64}
        eff, ev = _corroborate(data, "macbook air 64gb", "m1")
        assert eff["chip"] is None
        assert ev["chip"] == "none"
        assert ev["ram_gb_impossivel"] == 64


class TestDefeitoGrave:
    @pytest.mark.parametrize(
        "defeito",
        [
            "pantalla rota",
            "display manchado",
            "pantalla no funciona",
            "no enciende",
            "no da imagen",
            "sin video",
            "placa quemada",
            "placa dañada",
            "mojado",
            "para piezas",
            "despiece",
            "icloud bloqueado",
            "bloqueo de activacion",
            "solo cambio",
            "solo la caja",
        ],
    )
    def test_frase_de_defeito_grave_e_reconhecida(self, defeito):
        assert _GRAVE_RX.search(defeito), defeito

    @pytest.mark.parametrize(
        "ok",
        [
            "pantalla impecable",
            "funciona perfectamente",
            "bateria al 92%",
            "con caja y cargador",
        ],
    )
    def test_nao_condena_anuncio_bom(self, ok):
        assert not _GRAVE_RX.search(ok), ok

    def test_a_regua_e_por_perfil_de_proposito(self):
        # A cracked screen rules out a MacBook but is an opportunity on an iPhone.
        assert _GRAVE_RX.search("pantalla rota")
        iphone = get_profile("iphone")
        assert not iphone.grave_defect_rx.search("pantalla rota")


class TestScorePenalty:
    def test_bateria_com_900_ciclos_perde_pontos(self):
        assert _score_penalty({"battery_cycles": 900}) == -8.0

    def test_ate_800_ciclos_ou_sem_numero_nao_perde_pontos(self):
        assert _score_penalty({"battery_cycles": 800}) == 0.0
        assert _score_penalty({}) == 0.0
        assert _score_penalty({"battery_cycles": "900"}) == 0.0


class TestSilencioDoEscopo:
    """Intel is skipped silently; only unrecognized chips warn."""

    @pytest.mark.parametrize("intel", ["intel", "i5", "i7", "core i5"])
    def test_chip_intel_sai_sem_aviso(self, intel):
        # Out of scope is not an incomplete catalog.
        assert _unknown_spec({"family": "air", "chip": intel}) is None

    def test_chip_futuro_nao_avisa_porque_vira_chave(self):
        assert _unknown_spec({"family": "pro", "chip": "m6"}) is None
        assert MACBOOK.build_keys({"family": "pro", "chip": "m6"})[0] is not None

    @pytest.mark.parametrize("lixo", ["snapdragon", "ryzen 7", "m1_ultra"])
    def test_chip_irreconhecivel_gera_aviso(self, lixo):
        aviso = _unknown_spec({"family": "air", "chip": lixo})
        assert aviso is not None and lixo in aviso

    def test_familia_irreconhecivel_gera_aviso(self):
        aviso = _unknown_spec({"family": "ultrabook", "chip": "m1"})
        assert aviso is not None and "ultrabook" in aviso

    def test_sem_dados_nao_avisa(self):
        assert _unknown_spec({}) is None
        assert _unknown_spec({"family": "unknown", "chip": "unknown"}) is None


class TestAvisoSobreviveNoPayloadEfetivo:
    """`unknown_spec` receives the effective payload (contract in base.py).

    Unknown chips survive in the parallel `chip_desconhecido` field, while `chip`
    stays None so no key is built from them.
    """

    @pytest.mark.parametrize(
        "chip,strong",
        [
            ("m5 ultra", "macbook air m5 ultra 16gb precintado"),
            ("snapdragon", "portatil con snapdragon x elite"),
            ("ryzen 7", "macbook con ryzen 7 dentro"),
        ],
    )
    def test_chip_fora_do_catalogo_chega_ao_aviso(self, chip, strong):
        eff, _ev = _corroborate({"family": "air", "chip": chip}, strong, "")
        assert eff["chip_desconhecido"] == chip
        assert _unknown_spec(eff) == f"chip {chip}"

    def test_o_chip_desconhecido_nao_vira_chave(self):
        # The parallel field warns but never scores: a key from an unknown chip would
        # become its own reference price.
        eff, _ev = _corroborate(
            {"family": "air", "chip": "m5 ultra", "ram_gb": 16}, "macbook air m5 ultra", ""
        )
        assert eff["chip"] is None
        assert MACBOOK.build_keys(eff)[0] is None

    def test_chip_conhecido_sem_eco_continua_sem_aviso(self):
        # An unconfirmed known chip is not an incomplete catalog.
        eff, _ev = _corroborate({"family": "air", "chip": "m3"}, "macbook air 8gb", "")
        assert eff["chip"] is None
        assert "chip_desconhecido" not in eff
        assert _unknown_spec(eff) is None

    def test_familia_fora_do_catalogo_continua_avisando(self):
        eff, _ev = _corroborate({"family": "ultrabook", "chip": "m1"}, "macbook ultrabook m1", "")
        assert _unknown_spec(eff) == "familia ultrabook"

    @pytest.mark.parametrize(
        "data,strong",
        [
            ({"family": "air", "chip": "m3"}, "macbook air m3"),
            ({"family": "air", "chip": "m5 ultra"}, "macbook air m5 ultra"),
            ({"family": "pro", "chip": "m1_pro"}, "macbook pro m1 pro"),
            ({"family": "air", "chip": "intel"}, "macbook air i5 2017"),
            ({"family": "neo", "chip": "a18_pro"}, "macbook neo 256gb"),
            ({"family": "air", "chip": "snapdragon"}, "portatil snapdragon"),
        ],
    )
    def test_o_chip_do_efetivo_e_sempre_canonico_ou_nulo(self, data, strong):
        # The effective payload never carries a chip that `normalize_chip` rejects,
        # so the raw-chip branch cannot fire here.
        eff, _ev = _corroborate(data, strong, "")
        chip = eff.get("chip")
        assert chip is None or normalize_chip(chip) is not None


class TestRecusaContraditoria:
    @pytest.mark.parametrize(
        "inconsistencia, chip",
        [
            ("el chip m5 no existe, producto inventado", "m5"),
            ("chip M5 Max nao existe comercialmente", "m5_max"),
            ("el chip m5 pro no existe en el mercado", "m5_pro"),
            ("el a18 pro no fue lanzado", "a18_pro"),
            # The catalog treats m6 as real, so denying it is a contradiction.
            ("el chip m6 no existe", "m6"),
        ],
        ids=[
            "nega-chip-do-catalogo-em-espanhol",
            "negacao-em-portugues-tambem-conta",
            "pega-o-sufixo-e-nao-o-chip-base",
            "neo-protegido",
            "chip-futuro-tambem-protegido",
        ],
    )
    def test_recusa_que_nega_chip_real_devolve_o_chip(self, inconsistencia, chip):
        data = {
            "is_target": False,
            "inconsistencies": [inconsistencia],
        }
        assert _denied_spec(data) == chip

    def test_recusa_legitima_nao_devolve_chip(self):
        for frase in (
            "es solo una funda para macbook",
            "portatil dell, no es apple",
            "es un cargador suelto",
        ):
            assert _denied_spec({"is_target": False, "inconsistencies": [frase]}) is None, frase

    @pytest.mark.parametrize(
        "aceito, inconsistencia",
        [
            (
                False,
                (
                    "el numero de serie indicado no existe en la base de apple, y "
                    "ademas de eso el vendedor afirma que el portatil lleva chip m5"
                ),
            ),
            (True, "el chip m5 no existe"),
        ],
        ids=["negacao-longe-do-chip-nao-conta", "anuncio-aceito-nunca-e-contradicao"],
    )
    def test_recusa_sem_contradicao_nao_e_protegida(self, aceito, inconsistencia):
        data = {
            "is_target": aceito,
            "inconsistencies": [inconsistencia],
        }
        assert _denied_spec(data) is None

    def test_queixas_separadas_nao_se_misturam(self):
        data = {
            "is_target": False,
            "inconsistencies": [
                "el modelo a534 no existe",
                "chip m1 citado solo en el campo estructurado",
            ],
        }
        assert _denied_spec(data) is None

    def test_sem_inconsistencias_nao_dispara(self):
        assert _denied_spec({"is_target": False}) is None
        assert _denied_spec({"is_target": False, "inconsistencies": []}) is None

    def test_perfil_expoe_a_funcao(self):
        data = {"is_target": False, "inconsistencies": ["el chip m5 no existe"]}
        assert MACBOOK.denied_spec(data) == "m5"


class TestFrase:
    def test_afirma_os_chips_que_a_ia_negava(self):
        frase = _frase_chips_reais()
        for chip in ("M5 Pro", "M5 Max", "M5", "M4", "A18 Pro"):
            assert chip in frase, chip

    def test_traz_o_ano_de_lancamento(self):
        frase = _frase_chips_reais()
        assert "2025" in frase and "2026" in frase

    def test_grafia_que_o_vendedor_usa(self):
        frase = _frase_chips_reais({"m5_pro"}, {"m5_pro": 2026})
        assert "M5 Pro (2026)" in frase
        assert "m5_pro" not in frase

    def test_chip_novo_aparece_sozinho(self):
        frase = _frase_chips_reais({"m6"}, {"m6": 2026})
        assert "M6 (2026)" in frase

    def test_ano_faltando_nao_passa_calado(self):
        # Fail here rather than send an undated chip to the LLM.
        with pytest.raises(KeyError):
            _frase_chips_reais({"m9"}, {})


class TestPrompt:
    def test_a_frase_entra_nas_regras(self):
        assert _frase_chips_reais() in _PROMPT_RULES

    def test_avisa_que_chip_futuro_e_real(self):
        assert f"M{_GERACAO_MAX_CONHECIDA + 1}" in _PROMPT_RULES
        assert "NAO recuse" in _PROMPT_RULES

    def test_declara_o_idioma_e_o_escopo(self):
        assert "ESPANHOL" in _PROMPT_RULES
        assert "intel" in _PROMPT_RULES.lower()

    def test_ensina_o_ncore_e_os_sinais(self):
        t = _PROMPT_RULES.lower()
        for termo in ("10-core", "icloud", "battery_cycles", "pantalla", "neo"):
            assert termo in t, termo
