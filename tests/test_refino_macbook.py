"""Refino do MacBook (06/12/2026), medido no acervo das buscas 8 e 11.

Cada frase daqui e de um anuncio real do Wallapop (id no comentario).
"""
from __future__ import annotations

import pytest

from app.ai.portao import MOTIVO_BLOQUEIO, MOTIVO_TECLADO, explica_alvo
from app.aparelho import bloqueio
from app.models import Analysis, Listing, Search
from app.products.macbook import (_corroborate, build_variant_key,
                                  polegada_do_texto, polegadas_validas,
                                  variant_label)
from app.teclado import falha_de_teclado


def _chave(data, strong, weak=""):
    eff, ev = _corroborate(data, strong, weak)
    chave, _ = build_variant_key(eff.get("family"), eff.get("chip"),
                                 eff.get("ram_gb"), eff.get("ssd_gb"),
                                 eff.get("screen_inches"))
    return chave, ev


class TestPolegadaPorChip:
    def test_pro_com_m1_comum_e_13_e_nao_14(self):
        """59 anuncios do Pro M1 13" viviam em `pro_m1_14pol_8_256`."""
        chave, _ = _chave({"family": "pro", "chip": "m1", "ram_gb": 8,
                           "ssd_gb": 256}, "macbook pro m1 2020 8gb 256gb")
        assert chave == "pro_m1_13pol_8_256"
        assert "13\"" in variant_label(chave)

    def test_pro_com_m3_comum_continua_14(self):
        assert build_variant_key("pro", "m3", 8, 512)[0] == "pro_m3_14pol_8_512"

    def test_chip_pro_com_tela_13_cai_na_base_14(self):
        # e65q083rym6o: "MacBook Pro 14' (M1 pro, 2021)" e a IA leu 13
        assert build_variant_key("pro", "m1_pro", 16, 512, 13)[0] == \
            "pro_m1_pro_14pol_16_512"

    def test_air_m2_tem_15(self):
        assert build_variant_key("air", "m2", 8, 256, 15)[0] == "air_m2_15pol_8_256"
        assert polegadas_validas("air", "m1") == (13,)

    def test_chip_futuro_nao_e_validado(self):
        assert polegadas_validas("pro", "m6") is None


class TestPolegadaDoTexto:
    @pytest.mark.parametrize("texto, esperado", [
        ("macbook pro 14\" m1", 14),
        ("macbook pro 14” m1 plateado", 14),
        ("macbook pro 14' (m1 pro, 2021)", 14),
        ("portatil macbook pro de 14,2 pulgadas", 14),
        ("macbook pro 14 m1 plata", 14),            # w67v58rgl76x
        ("macbook pro m1 pro (14) plata", 14),       # nz08eyr5ed6o
        ("macbook pro 16gb 512gb", None),            # 16 e RAM
        ("macbook pro m1 y iphone 14 pro max", None),
        ("pantalla de 14 o 16 pulgadas (segun modelo)", None),  # 36e5ermykv6d
        ("tengo el de 14\" y el de 16\"", None),
    ])
    def test_le_so_o_que_e_tela(self, texto, esperado):
        assert polegada_do_texto(texto) == esperado


class TestM1ComTelaGrandeEhM1Pro:
    def test_pro_14_m1_16gb_vira_m1_pro(self):
        # vjre74ne1lzk: "MacBook Pro 14 M1 16GB 512GB" (790 EUR)
        chave, ev = _chave({"family": "pro", "chip": "m1", "ram_gb": 16,
                            "ssd_gb": 512}, "macbook pro 14 m1 16gb 512gb")
        assert chave == "pro_m1_pro_14pol_16_512"
        assert ev["chip_pela_tela"] == "m1"

    def test_pro_16_m1_vira_m1_pro_16(self):
        # vjre0y8k14zk: "MacBook Pro 16” M1 - 2021"
        chave, _ = _chave({"family": "pro", "chip": "m1"},
                          "macbook pro 16” m1 - 2021")
        assert chave == "pro_m1_pro_16pol_16_512"

    def test_32gb_deixa_de_ser_impossivel_no_m1_pro(self):
        # pzpkn7denmj3: "pantalla de 14 pulgadas y chip M1 ... memoria 32 GB"
        chave, _ = _chave({"family": "pro", "chip": "m1", "ram_gb": 32,
                           "ssd_gb": 512},
                          "macbook pro 14” m1. pantalla de 14 pulgadas y chip "
                          "m1. disco 500 gb y memoria 32 gb.")
        assert chave == "pro_m1_pro_14pol_32_512"

    def test_m1_13_continua_m1(self):
        chave, _ = _chave({"family": "pro", "chip": "m1", "ram_gb": 8},
                          "macbook pro m1 13\" 8gb")
        assert chave == "pro_m1_13pol_8_256"

    def test_air_nao_e_promovido(self):
        chave, _ = _chave({"family": "air", "chip": "m2"},
                          "macbook air 15\" m2")
        assert chave == "air_m2_15pol_8_256"


class TestTela13DesmenteChipPro:
    """1301366914: "MacBook Pro 13 Pulgadas." avisado como M1 Pro 14"."""

    def test_m1_pro_com_13_escrito_vira_m1_13(self):
        chave, ev = _chave({"family": "pro", "chip": "m1_pro", "ram_gb": 16,
                            "ssd_gb": 512, "screen_inches": 14},
                           "macbook pro 13 pulgadas. macbook m1 pro 16gb 512gb")
        assert chave == "pro_m1_13pol_16_512"
        assert ev["chip_pela_tela"] == "m1_pro"
        assert "13\"" in variant_label(chave)

    def test_m2_max_com_13_vira_m2(self):
        chave, _ = _chave({"family": "pro", "chip": "m2_max"},
                          "macbook pro m2 max 13\"")
        assert chave == "pro_m2_13pol_8_256"

    def test_m3_pro_com_13_fica_sem_chave(self):
        # Pro 13" com M3 nunca existiu: o texto se contradiz
        chave, ev = _chave({"family": "pro", "chip": "m3_pro"},
                           "macbook pro m3 pro 13 pulgadas")
        assert chave is None
        assert ev["chip_refutado"] == "m3_pro"

    def test_13_so_da_ia_nao_rebaixa(self):
        # O 13 que so a IA disse continua perdendo para o chip
        chave, _ = _chave({"family": "pro", "chip": "m1_pro", "ram_gb": 16,
                           "ssd_gb": 512, "screen_inches": 13},
                          "macbook pro m1 pro 16gb 512gb")
        assert chave == "pro_m1_pro_14pol_16_512"


class TestChipQueAIaOmitiu:
    def test_chip_do_titulo_preenche(self):
        # w67v1eo4v86x: "MacBook Pro 14 M1 Pro", IA devolveu chip vazio
        chave, _ = _chave({"family": "pro", "chip": None, "ssd_gb": 512},
                          "macbook pro 14 m1 pro. 512gb ssd")
        assert chave == "pro_m1_pro_14pol_16_512"

    def test_familia_do_titulo_preenche(self):
        # 8j380vn872z9: "MacBook Pro 14 M1 (2021)", family e chip vazios
        chave, _ = _chave({"family": None, "chip": None},
                          "macbook pro 14 m1 (2021)")
        assert chave == "pro_m1_pro_14pol_16_512"

    def test_duas_geracoes_nao_decidem(self):
        chave, _ = _chave({"family": "pro", "chip": None},
                          "macbook pro m1, mas rapido que un m2")
        assert chave is None

    def test_chip_da_ia_nao_e_sobrescrito(self):
        chave, _ = _chave({"family": "pro", "chip": "m3", "ram_gb": 8,
                           "ssd_gb": 512}, "macbook pro m3 14\" 8gb 512gb")
        assert chave == "pro_m3_14pol_8_512"


class TestTeclado:
    @pytest.mark.parametrize("frase", [
        "Importante: No funciona el “click” del touchpad.",   # pj949eel426e
        "touchid no funciona",                                # pzpkl44rglj3
        "la tecla de mayuscula señalada en azul falla",       # 3zlmy82dl8jx
        "no le va el trackpad y por eso incluye el magic mouse",
        "le falla la letra h y la x",
        "el teclado le callo un liquido y algunas letras no funcionan",
        "MacBook Pro 14” M1 Pro (2021) - Teclado dañado",
        "- fallo touch id",
    ])
    def test_falha_real_e_achada(self, frase):
        assert falha_de_teclado(frase)

    @pytest.mark.parametrize("frase", [
        # v6gpdqm20n6e
        "Todo funciona perfecto: pantalla, teclado, trackpad, puertos y altavoces.",
        "La tecla ↓ tiene un poco de holgura, aunque funciona perfectamente.",
        "Teclas nuevas, impecable estado",
        "teclado sin ningun fallo",
        "al comprarlo en otro pais no le va la letra ñ",   # qzmm2gnkylzv: layout
        "Bateria con servicio recomendado",                # bateria nao e trava
    ])
    def test_sem_falha_passa(self, frase):
        assert falha_de_teclado(frase) is None


class TestBloqueioNegado:
    @pytest.mark.parametrize("frase", [
        "MDM: ausente (se puede restablecer/actualizar).",        # 0j284xyqqvjy
        "✅ libre de icloud y bloqueos (mdm). restaurado de fábrica.",  # 36e535mwkq6d
        "✅ totalmente libre de icloud, mdm y bloqueos.",           # w67vmy93386x
        "se entrega con el bloqueo de activación desactivado",     # nzxe7rp41p62
        "libre de bloqueos id apple/mdm - procesador",
    ])
    def test_anuncio_limpo_nao_e_bloqueado(self, frase):
        assert bloqueio(frase) is None

    @pytest.mark.parametrize("frase", [
        "bloqueo mdm con bypass realizado",                        # qjwrk0wd1e6o
        "MacBook pro con MDM A2251",
        "icloud bloqueado, sin cargador",
    ])
    def test_bloqueio_real_continua(self, frase):
        assert bloqueio(frase)


def _cenario(descricao, perfil="macbook", chave="pro_m1_pro_14pol_16_512"):
    search = Search(name="alvo", url="u", api_params="{}", min_score=70,
                    teto_eur=650, margem_pct=15,
                    variantes_permitidas="pro_m1_pro_14pol_16*",
                    profile_key=perfil)
    listing = Listing(id="x1", title="MacBook Pro 14 M1 Pro", description=descricao,
                      price=600)
    analysis = Analysis(listing_id="x1", trigger="new", score=80,
                        profile_key=perfil, variant_key=chave)
    return search, listing, analysis


class TestPortao:
    def test_trackpad_sem_clique_cala(self):
        assert explica_alvo(*_cenario("No funciona el click del touchpad.")) == (
            False, MOTIVO_TECLADO)

    def test_teclado_so_vale_para_macbook(self):
        cenario = _cenario("no funciona el touch id", perfil="iphone",
                           chave="iphone_15_pro_256")
        cenario[0].variantes_permitidas = ""
        assert explica_alvo(*cenario)[0] is True

    def test_bateria_pedindo_troca_continua_avisando(self):
        # 4z4859kl3mjy: decisao do dono, bateria so avisa
        cenario = _cenario("Tiene el mensaje de cambio de bateria (700 ciclos).")
        assert explica_alvo(*cenario)[0] is True

    def test_libre_de_mdm_avisa(self):
        assert explica_alvo(*_cenario("libre de icloud, mdm y bloqueos"))[0]

    def test_mdm_com_bypass_cala(self):
        assert explica_alvo(*_cenario("bloqueo mdm con bypass realizado")) == (
            False, MOTIVO_BLOQUEIO)
