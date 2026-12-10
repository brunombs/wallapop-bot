"""Apple Watch profile tests (`app/products/watch.py`).

In scope: Series 10 onwards and every Ultra; Series 9 or older and any SE are
skipped silently; unknown lines warn.

Case, material and cellular only count with textual evidence, otherwise they
fall back to the cheapest config. The Ultra has a single configuration.
"""

import subprocess
import sys
from pathlib import Path

import pytest

from app.products import senales_es
from app.products.base import get_profile
from app.products.watch import (
    _CAIXA_BASE,
    _ECO_MATERIAL,
    _EXTRA_FIELDS,
    _FLAGS,
    _GERACAO_MAX_CONHECIDA,
    _GRAVE_RX,
    _MATERIAL_BASE,
    _PESOS,
    _PROMPT_RULES,
    _SERIES,
    _SERIES_MIN,
    _SINAIS_WATCH,
    _ULTRA,
    _ULTRA_MAX_CONHECIDO,
    PROFILE,
    _corroborate,
    _denied_spec,
    _frase_modelos_reais,
    _normalize_model,
    _out_of_scope,
    _text_flags,
    _text_flags_compartilhados,
    _unknown_spec,
)

RAIZ = Path(__file__).resolve().parents[1]

WATCH = get_profile("watch")

# Flags this profile produces, from both sources.
PROPRIAS = tuple(nome for nome, _rx, _guarda in _SINAIS_WATCH)
PRODUZIDAS = set(PROPRIAS) | set(_FLAGS)


def _chave(data, strong, weak=""):
    """From the LLM payload to the key, through corroboration."""
    eff, ev = _corroborate(data, strong, weak)
    variante, _fallback, assumidos = WATCH.build_keys(eff)
    return variante, assumidos, ev


def _series(geracao=10, **extra):
    """Minimal Series payload."""
    return {"linha": "series", "geracao": geracao, **extra}


class TestRegistro:
    def test_identidade_do_perfil(self):
        assert PROFILE.key == "watch"
        assert PROFILE.display_name == "Apple Watch"
        # an explicit plural, instead of appending "s"
        assert PROFILE.display_name_plural == "Apple Watches"
        assert PROFILE.noun == "Apple Watch"
        assert PROFILE.example_url.startswith("https://es.wallapop.com/")

    def test_piso_de_preco(self):
        # 60 EUR: the default floor of 100 would drop valid comparables.
        assert PROFILE.ref_price_floor_eur == 60

    def test_spec_props_do_wallapop(self):
        assert PROFILE.spec_props == ("brand", "model", "condition")

    def test_importar_o_pacote_basta_para_registrar(self):
        codigo = "import app.products as p; print(p.get_profile('watch').key)"
        r = subprocess.run([sys.executable, "-c", codigo], cwd=RAIZ, capture_output=True, text=True)
        assert r.returncode == 0, r.stderr
        assert r.stdout.strip() == "watch"

    def test_hooks_ligados_no_perfil(self):
        assert PROFILE.corroborate is not None
        assert PROFILE.text_flags is not None
        assert PROFILE.grave_defect_rx is not None
        assert PROFILE.unknown_spec({"linha": "hermes"}) is not None
        assert PROFILE.out_of_scope("apple watch series 8") is True
        assert PROFILE.score_penalty({"flags": ["pantalla_rota"]}) == -10


class TestCatalogo:
    def test_series_do_brief(self):
        assert _SERIES == {
            10: (2024, (42, 46), ("aluminio", "titanio")),
            11: (2025, (42, 46), ("aluminio", "titanio")),
            12: (2026, (42, 46), ("aluminio", "titanio")),
        }

    def test_ultra_do_brief(self):
        assert _ULTRA == {1: 2022, 2: 2023, 3: 2025}

    def test_cortes_e_bases(self):
        assert _SERIES_MIN == 10
        assert max(_SERIES) == _GERACAO_MAX_CONHECIDA
        assert max(_ULTRA) == _ULTRA_MAX_CONHECIDO
        # The base is the cheapest config, so a good price there is always good.
        assert min(min(caixas) for _a, caixas, _m in _SERIES.values()) == _CAIXA_BASE
        assert _MATERIAL_BASE == "aluminio"

    def test_toda_entrada_do_catalogo_sobrevive_a_normalizacao(self):
        # The catalog must not list a generation that the parser rejects.
        for ger in _SERIES:
            assert _normalize_model("series", ger) == f"watch_series_{ger}"
        for ger in _ULTRA:
            assert _normalize_model("ultra", ger) == f"watch_ultra_{ger}"

    def test_todo_material_do_catalogo_tem_eco(self):
        # A material with no echo pattern could never be proven.
        for _ano, _caixas, materiais in _SERIES.values():
            for material in materiais:
                assert material in _ECO_MATERIAL, material


class TestNormalizacao:
    @pytest.mark.parametrize(
        "linha,geracao,esperado",
        [
            ("series", 10, "watch_series_10"),
            ("Series", 11, "watch_series_11"),
            ("serie", 10, "watch_series_10"),
            ("ultra", 2, "watch_ultra_2"),
            ("Ultra", 3, "watch_ultra_3"),
            # a bare "Apple Watch Ultra" is the Ultra 1
            ("ultra", None, "watch_ultra_1"),
        ],
    )
    def test_dentro_do_escopo(self, linha, geracao, esperado):
        assert _normalize_model(linha, geracao) == esperado

    @pytest.mark.parametrize(
        "linha,geracao",
        [
            ("se", None),
            ("se", 2),
            ("se", 3),
            ("SE", 2),
            ("series", 9),
            ("series", 8),
            ("series", 3),  # below the cutoff
            ("series", None),  # bare "Apple Watch"
            ("unknown", 10),
            (None, 10),
            ("", 10),
        ],
    )
    def test_fora_do_escopo_devolve_none(self, linha, geracao):
        assert _normalize_model(linha, geracao) is None

    def test_geracao_em_texto_ainda_e_numero(self):
        # the LLM may send "10" as a string
        assert _normalize_model("series", "10") == "watch_series_10"


class TestFuturoPorRegra:
    """A generation above the known ones is treated as real."""

    def test_series_futura_e_aceita(self):
        assert _normalize_model("series", 12) == "watch_series_12"
        assert _normalize_model("series", 15) == "watch_series_15"

    def test_ultra_futuro_e_aceito(self):
        assert _normalize_model("ultra", 4) == "watch_ultra_4"
        assert _normalize_model("ultra", 9) == "watch_ultra_9"

    def test_series_futura_herda_caixas_e_materiais_da_ultima_conhecida(self):
        vk, _fb, assumed = WATCH.build_keys(
            _series(12, caixa_mm=46, material="titanio", cellular=True)
        )
        assert vk == "watch_series_12_46_titanio_cell"
        assert assumed == []

    def test_nenhuma_chave_futura_nasce_com_campo_nulo(self):
        # A generation missing from the table must not put None in the key.
        for ger in (12, 13, 20):
            vk, _fb, _a = WATCH.build_keys(_series(ger))
            assert vk and "None" not in vk


class TestChaves:
    """Key: line, generation, case, material and GPS/cellular."""

    def test_tudo_informado(self):
        vk, fb, assumed = WATCH.build_keys(
            _series(10, caixa_mm=46, material="titanio", cellular=True)
        )
        assert vk == "watch_series_10_46_titanio_cell"
        assert fb == "watch_series_10"
        assert assumed == []

    def test_nada_informado_cai_para_a_configuracao_mais_barata(self):
        vk, fb, assumed = WATCH.build_keys(_series(10))
        assert vk == "watch_series_10_42_aluminio_gps"
        assert fb == "watch_series_10"
        assert assumed == ["caixa", "material", "conectividade"]

    def test_celular_negado_nao_e_suposicao(self):
        vk, _fb, assumed = WATCH.build_keys(
            _series(11, caixa_mm=42, material="aluminio", cellular=False)
        )
        assert vk == "watch_series_11_42_aluminio_gps"
        assert assumed == []

    def test_caixa_que_a_geracao_nao_vende_cai_para_a_base(self):
        # 41mm belongs to the Series 9, so accepting it would invent a variant.
        vk, _fb, assumed = WATCH.build_keys(_series(10, caixa_mm=41))
        assert vk.startswith("watch_series_10_42_")
        assert "caixa" in assumed

    def test_material_que_a_geracao_nao_vende_cai_para_a_base(self):
        vk, _fb, assumed = WATCH.build_keys(_series(10, material="acero"))
        assert "_aluminio_" in vk
        assert "material" in assumed

    def test_ultra_e_configuracao_unica_sem_sufixos(self):
        vk, fb, assumed = WATCH.build_keys({"linha": "ultra", "geracao": 2})
        assert vk == "watch_ultra_2"
        assert fb == "watch_ultra_2"
        assert assumed == []

    def test_ultra_ignora_os_eixos_que_nao_existem_nele(self):
        # The Ultra is sold in one config, so extra axes would only split the sample.
        vk, _fb, assumed = WATCH.build_keys(
            {
                "linha": "ultra",
                "geracao": 2,
                "caixa_mm": 42,
                "material": "aluminio",
                "cellular": False,
            }
        )
        assert vk == "watch_ultra_2"
        assert assumed == []

    @pytest.mark.parametrize(
        "data",
        [
            {"linha": "se", "geracao": 2, "caixa_mm": 44},
            {"linha": "series", "geracao": 8, "caixa_mm": 45},
            {"linha": "series"},
            {"caixa_mm": 46, "material": "titanio", "cellular": True},
        ],
    )
    def test_fora_do_escopo_nao_gera_chave(self, data):
        assert WATCH.build_keys(data) == (None, None, [])


class TestLabel:
    @pytest.mark.parametrize(
        "chave,rotulo",
        [
            ("watch_series_10_46_aluminio_gps", "Apple Watch Series 10 46mm alumínio GPS"),
            ("watch_series_11_42_titanio_cell", "Apple Watch Series 11 42mm titânio Cellular"),
            ("watch_ultra_2", "Apple Watch Ultra 2"),
            # the first Ultra has no number in its name
            ("watch_ultra_1", "Apple Watch Ultra"),
            ("watch_ultra_3", "Apple Watch Ultra 3"),
        ],
    )
    def test_rotulos(self, chave, rotulo):
        assert WATCH.label(chave) == rotulo

    def test_fallback_key_nao_vira_rotulo_quebrado(self):
        assert WATCH.label("watch_series_10") == "Apple Watch Series 10"

    def test_sem_chave(self):
        assert "Apple Watch" in WATCH.label(None)

    @pytest.mark.parametrize(
        "chave",
        [
            "",
            "watch_series_10_42",
            "watch_pro_10",
            "ipad_air_6_256_wifi",
            "watch_series_dez_42_aluminio_gps",
            "watch_series_10_42_aluminio_4g",
        ],
    )
    def test_chave_estranha_nao_explode_dentro_da_notificacao(self, chave):
        # Stored keys may come from an older catalog, so the label must not raise.
        assert WATCH.label(chave) == "Apple Watch nao identificado"


class TestCorroboracaoDoModelo:
    """The generation needs textual evidence, otherwise there is no key."""

    @pytest.mark.parametrize(
        "texto",
        [
            "apple watch series 10 impecable",
            "apple watch serie 10 como nuevo",
            "vendo apple watch s10 con caja",
            "apple watch 10 con caja",
            "apple watch s10 46mm",
        ],
    )
    def test_eco_da_geracao_no_texto_forte(self, texto):
        eff, ev = _corroborate(_series(10), texto, "")
        assert ev.get("model") == "text"
        assert eff.get("linha") == "series"

    def test_sem_eco_nenhum_o_modelo_morre_calado(self):
        # An LLM-only generation must not feed that variant's median.
        vk, _assumed, ev = _chave(_series(10), "vendo apple watch con dos correas")
        assert ev.get("model") == "none"
        assert vk is None

    def test_eco_so_nos_atributos_estruturados_limita_a_confianca(self):
        eff, ev = _corroborate(_series(10), "reloj apple impecable", "apple watch series 10")
        assert ev.get("model") == "props"
        assert ev.get("confidence_cap") == 0.4
        assert eff.get("linha") == "series"

    def test_geracao_de_outro_numero_nao_prova_a_da_ia(self):
        # When the LLM and the seller differ, the text wins.
        vk, _assumed, ev = _chave(_series(11), "apple watch series 10 impecable")
        assert ev.get("model") == "text"
        assert vk == "watch_series_10_42_aluminio_gps"

    def test_texto_com_duas_geracoes_nao_corrige_a_ia(self):
        vk, _assumed, ev = _chave(_series(11), "apple watch series 10. cambio por series 9")
        assert ev.get("model") == "none"
        assert vk is None

    def test_texto_que_nomeia_series_antigo_sai_calado(self):
        vk, _assumed, _ev = _chave(_series(11), "apple watch series 8 45mm")
        assert vk is None

    @pytest.mark.parametrize(
        "texto",
        [
            "apple watch, tambien vendo samsung galaxy s10",
            "vendo apple watch y un galaxy s10 barato",
        ],
    )
    def test_a_forma_curta_de_outra_marca_nao_prova_a_serie(self, texto):
        vk, _assumed, ev = _chave(_series(10), texto)
        assert ev.get("model") == "none"
        assert vk is None

    def test_ultra_com_numero_ecoa(self):
        vk, _assumed, ev = _chave({"linha": "ultra", "geracao": 2}, "apple watch ultra 2")
        assert ev.get("model") == "text"
        assert vk == "watch_ultra_2"

    def test_ultra_sem_numero_cai_para_o_primeiro(self):
        # "Ultra" proves the line only, so it falls back to the cheapest, Ultra 1.
        vk, _assumed, ev = _chave(
            {"linha": "ultra", "geracao": 2}, "vendo apple watch ultra impecable"
        )
        assert vk == "watch_ultra_1"
        assert ev.get("geracao") == "none"

    def test_ultra_sem_eco_nenhum_morre_calado(self):
        vk, _assumed, ev = _chave({"linha": "ultra", "geracao": 2}, "reloj apple con correa")
        assert ev.get("model") == "none"
        assert vk is None


class TestGeracaoDoUltraVemDoTexto:
    """Fall back to Ultra 1 only when the text names no other generation.

    Otherwise pricier units pollute the `watch_ultra_1` median and cause false
    alerts.
    """

    @pytest.mark.parametrize(
        "alegada,texto,esperado",
        [
            # the LLM is wrong, the seller is right
            (3, "apple watch ultra 2 impecable", "watch_ultra_2"),
            (1, "apple watch ultra 3 nuevo", "watch_ultra_3"),
            # spelled-out ordinal
            (2, "apple watch ultra segunda generacion", "watch_ultra_2"),
            (1, "apple watch ultra tercera generacion", "watch_ultra_3"),
            # Roman numeral
            (2, "apple watch ultra II 49mm titanio", "watch_ultra_2"),
            (1, "apple watch ultra III con caja", "watch_ultra_3"),
            # abbreviated ordinal
            (3, "apple watch ultra 2a generacion", "watch_ultra_2"),
        ],
    )
    def test_a_geracao_nomeada_no_texto_manda(self, alegada, texto, esperado):
        vk, _assumed, ev = _chave({"linha": "ultra", "geracao": alegada}, texto)
        assert vk == esperado
        assert ev.get("geracao") == "text"

    @pytest.mark.parametrize(
        "texto",
        [
            "vendo apple watch ultra impecable",
            # "de segunda mano" means used, not second generation
            "apple watch ultra de segunda mano, poco uso",
            # 49mm is the case, not the generation
            "apple watch ultra 49 mm titanio",
        ],
    )
    def test_sem_geracao_nomeada_continua_caindo_para_o_primeiro(self, texto):
        vk, _assumed, ev = _chave({"linha": "ultra", "geracao": 2}, texto)
        assert vk == "watch_ultra_1"
        assert ev.get("geracao") == "none"

    def test_o_texto_ambiguo_cai_para_a_geracao_mais_barata(self):
        # two generations named, none proven: the cheaper one wins
        vk, _assumed, _ev = _chave(
            {"linha": "ultra", "geracao": 3}, "apple watch ultra 2, cambio por ultra 3"
        )
        assert vk == "watch_ultra_2"

    def test_props_com_a_geracao_inteira_ganha_do_ultra_seco_do_texto(self):
        # Evidence in structured attributes still counts, with its confidence cap.
        eff, ev = _corroborate(
            {"linha": "ultra", "geracao": 2},
            "vendo apple watch ultra impecable",
            "apple watch ultra 2",
        )
        vk, _fb, _assumed = WATCH.build_keys(eff)
        assert vk == "watch_ultra_2"
        assert ev.get("model") == "props"
        assert ev.get("confidence_cap") == 0.4

    @pytest.mark.parametrize(
        "texto",
        [
            # Punctuation separates ideas: "Ultra, 2 correas" is not an Ultra 2.
            "apple watch ultra, 2 correas de regalo",
            "apple watch ultra 2 correas incluidas",
            "apple watch ultra, 2 pulseras y cargador",
            "apple watch ultra, 5 meses de garantia",
            "apple watch ultra. 8 meses de uso",
            "apple watch ultra, 3 dias de uso",
            # a sentence pause covers what the unit list misses
            "apple watch ultra, 2 cargadores incluidos",
            "apple watch ultra. 4 fotos reales en el anuncio",
            # After a hyphen, quantity nouns keep "2 cargadores" from meaning Ultra 2.
            "apple watch ultra - 2 cargadores incluidos",
            "apple watch ultra (2 cargadores incluidos)",
            "apple watch ultra [2 cargadores]",
            "apple watch ultra / 2 cargadores",
            "apple watch ultra - 2 esferas de regalo",
            "apple watch ultra (2 fotos)",
        ],
    )
    def test_numero_de_outra_coisa_nao_cunha_geracao(self, texto):
        vk, _assumed, _ev = _chave({"linha": "ultra", "geracao": 1}, texto)
        assert vk == "watch_ultra_1"

    @pytest.mark.parametrize(
        "texto,esperado",
        [
            # Parentheses, brackets and hyphens are part of a model name, not a pause.
            ("apple watch ultra (2ª generación)", "watch_ultra_2"),
            ("apple watch ultra [2ª gen]", "watch_ultra_2"),
            ("apple watch ultra - segunda generacion", "watch_ultra_2"),
            ("apple watch ultra (2) 49mm titanio", "watch_ultra_2"),
            ("apple watch ultra-3 impecable", "watch_ultra_3"),
            ("apple watch ultra / 2 / 49mm", "watch_ultra_2"),
        ],
    )
    def test_separador_dentro_do_nome_nao_e_fim_de_ideia(self, texto, esperado):
        # The LLM claims Ultra 1, so only reading the text can pass.
        vk, _assumed, _ev = _chave({"linha": "ultra", "geracao": 1}, texto)
        assert vk == esperado

    @pytest.mark.parametrize(
        "texto",
        [
            # line breaks and list markers end an idea too
            "apple watch ultra\n2 cargadores incluidos",
            "apple watch ultra\n* 2 cargadores incluidos",
            "apple watch ultra\n• 2 cargadores incluidos",
            "apple watch ultra\r\n2 cargadores incluidos",
        ],
    )
    def test_quebra_de_linha_e_marcador_de_lista_sao_pausa(self, texto):
        vk, _assumed, _ev = _chave({"linha": "ultra", "geracao": 1}, texto)
        assert vk == "watch_ultra_1"

    def test_o_contrato_de_juncao_separa_titulo_de_descricao(self):
        # Joining title and description with a space would create "ultra 2".
        from app.products.base import texto_forte

        vk, _assumed, _ev = _chave(
            {"linha": "ultra", "geracao": 1},
            texto_forte("Apple Watch Ultra", "2 cargadores incluidos, todo original"),
        )
        assert vk == "watch_ultra_1"

    def test_o_contrato_de_juncao_nao_quebra_o_eco_normal(self):
        from app.products.base import texto_forte

        vk, _assumed, _ev = _chave(
            {"linha": "ultra", "geracao": 1},
            texto_forte("Apple Watch Ultra 2", "49mm titanio, con caja"),
        )
        assert vk == "watch_ultra_2"

    @pytest.mark.parametrize(
        "texto",
        [
            "apple watch ultra, 5 meses de garantia",
            "apple watch ultra. 8 meses de uso",
        ],
    )
    def test_geracao_fantasma_nunca_e_cunhada(self, texto):
        # A nonexistent generation must not become a phantom key.
        vk, _assumed, _ev = _chave({"linha": "ultra", "geracao": 1}, texto)
        assert "watch_ultra_5" not in str(vk)
        assert "watch_ultra_8" not in str(vk)

    def test_numeral_acima_do_catalogo_nao_vira_geracao_pelo_texto(self):
        from app.products.watch import _ULTRA_MAX_CONHECIDO, _geracoes_ultra_no_texto

        assert _geracoes_ultra_no_texto(f"apple watch ultra {_ULTRA_MAX_CONHECIDO + 1}") == {
            _ULTRA_MAX_CONHECIDO + 1
        }
        # beyond the next one it is noise, not a generation
        assert _geracoes_ultra_no_texto(f"apple watch ultra {_ULTRA_MAX_CONHECIDO + 2}") == set()

    @pytest.mark.parametrize(
        "texto",
        [
            "tambien vendo samsung galaxy s24 ultra 2 anos",
            "vendo samsung galaxy s24 ultra impecable",
        ],
    )
    def test_ultra_de_outra_marca_nao_prova_nem_dirige_o_colapso(self, texto):
        # Other brands use "Ultra", so Apple context is required.
        vk, _assumed, ev = _chave({"linha": "ultra", "geracao": 2}, texto)
        assert vk is None
        assert ev.get("model") == "none"

    def test_o_contexto_apple_aceita_as_grafias_do_vendedor(self):
        for texto in ("apple watch ultra 2", "apple ultra 2", "aw ultra 2"):
            vk, _assumed, _ev = _chave({"linha": "ultra", "geracao": 2}, texto)
            assert vk == "watch_ultra_2", texto

    def test_geracao_so_nos_props_quando_a_alegada_nao_ecoa(self):
        eff, ev = _corroborate(
            {"linha": "ultra", "geracao": 3},
            "vendo apple watch ultra impecable",
            "apple watch ultra 2",
        )
        vk, _fb, _assumed = WATCH.build_keys(eff)
        assert vk == "watch_ultra_2"
        assert ev.get("geracao") == "props"
        assert ev.get("confidence_cap") == 0.4


class TestCorroboracaoDaCaixa:
    @pytest.mark.parametrize("texto", ["apple watch series 10 46mm", "apple watch series 10 46 mm"])
    def test_caixa_com_mm_ecoa(self, texto):
        vk, assumed, _ev = _chave(_series(10, caixa_mm=46), texto)
        assert vk.startswith("watch_series_10_46_")
        assert "caixa" not in assumed

    def test_caixa_solta_colada_a_geracao_ecoa(self):
        vk, assumed, _ev = _chave(_series(10, caixa_mm=46), "apple watch series 10 46 gps")
        assert vk.startswith("watch_series_10_46_")
        assert "caixa" not in assumed

    def test_caixa_sem_eco_cai_para_42(self):
        # 46mm costs more, so it needs the seller's word.
        vk, assumed, ev = _chave(_series(10, caixa_mm=46), "apple watch series 10 impecable")
        assert vk.startswith("watch_series_10_42_")
        assert "caixa" in assumed
        assert ev.get("caixa_mm") == "none"

    def test_numero_longe_da_geracao_nao_prova_a_caixa(self):
        vk, assumed, _ev = _chave(
            _series(10, caixa_mm=46), "apple watch series 10 impecable, envio 46 euros"
        )
        assert vk.startswith("watch_series_10_42_")
        assert "caixa" in assumed

    def test_preco_colado_na_geracao_nao_prova_a_caixa(self):
        # The unit is what separates a case size from a price.
        vk, assumed, ev = _chave(
            _series(10, caixa_mm=46), "apple watch series 10, 46 euros menos que en tienda"
        )
        assert vk.startswith("watch_series_10_42_")
        assert "caixa" in assumed
        assert ev.get("caixa_mm") == "none"

    def test_correa_de_outro_tamanho_nao_prova_a_caixa(self):
        # Straps are also sized in mm and must not set the case size.
        vk, assumed, ev = _chave(
            _series(10, caixa_mm=46),
            "apple watch series 10 42mm, incluyo correa de 46 mm de regalo",
        )
        assert vk.startswith("watch_series_10_42_")
        assert "caixa" in assumed
        assert ev.get("caixa_mm") == "none"

    def test_dois_tamanhos_no_texto_nao_provam_nem_o_alegado(self):
        # Two sizes in the listing are ambiguous, even for the LLM's claim.
        vk, assumed, _ev = _chave(
            _series(10, caixa_mm=42),
            "apple watch series 10 42mm, incluyo correa de 46 mm de regalo",
        )
        assert vk.startswith("watch_series_10_42_")
        assert "caixa" in assumed

    def test_um_tamanho_so_no_texto_continua_provando(self):
        vk, assumed, _ev = _chave(
            _series(10, caixa_mm=46),
            "apple watch series 10 46mm, incluyo dos correas de regalo",
        )
        assert vk.startswith("watch_series_10_46_")
        assert "caixa" not in assumed


class TestCorroboracaoDoMaterial:
    def test_titanio_exige_eco(self):
        vk, assumed, ev = _chave(_series(10, material="titanio"), "apple watch series 10 negro")
        assert "_aluminio_" in vk
        assert "material" in assumed
        assert ev.get("material") == "none"

    def test_titanio_com_eco_entra_na_chave(self):
        vk, assumed, _ev = _chave(
            _series(10, material="titanio"), "apple watch series 10 titanio natural"
        )
        assert "_titanio_" in vk
        assert "material" not in assumed

    def test_aluminio_tambem_precisa_de_eco_para_nao_ser_assumido(self):
        # Aluminum is the base, but a written material is not "assumed".
        vk, assumed, _ev = _chave(
            _series(10, material="aluminio"), "apple watch series 10 aluminio medianoche"
        )
        assert "_aluminio_" in vk
        assert "material" not in assumed


class TestCorroboracaoDoCelular:
    @pytest.mark.parametrize(
        "texto",
        [
            "apple watch series 10 celular",
            "apple watch series 10 cellular",
            "apple watch series 10 con lte",
            "apple watch series 10 esim activo",
            "apple watch series 10 con e-sim",
        ],
    )
    def test_celular_com_eco(self, texto):
        vk, assumed, _ev = _chave(_series(10, cellular=True), texto)
        assert vk.endswith("_cell")
        assert "conectividade" not in assumed

    def test_celular_sem_eco_cai_para_gps(self):
        # Cellular costs more, so it needs the seller's word.
        vk, assumed, ev = _chave(_series(10, cellular=True), "apple watch series 10 impecable")
        assert vk.endswith("_gps")
        assert "conectividade" in assumed
        assert ev.get("cellular") == "none"

    @pytest.mark.parametrize(
        "texto",
        [
            "apple watch series 10 sin esim",
            "apple watch series 10 solo gps",
            "apple watch series 10 version gps",
            "apple watch series 10, no tiene la version con esim",
        ],
    )
    def test_negacao_do_celular_pesa_mais_que_a_palavra(self, texto):
        vk, assumed, ev = _chave(_series(10, cellular=True), texto)
        assert vk.endswith("_gps")
        # negated is not the same as unproven: the seller wrote it
        assert ev.get("cellular") == "negado"
        assert "conectividade" not in assumed

    def test_conectividade_negada_pelo_vendedor_nao_e_suposicao(self):
        vk, assumed, _ev = _chave(_series(10, cellular=False), "apple watch series 10 solo gps")
        assert vk.endswith("_gps")
        assert "conectividade" not in assumed

    def test_solo_gps_vale_mesmo_quando_a_ia_omite_o_campo(self):
        # "solo gps" is written evidence, not an assumption.
        vk, assumed, ev = _chave(_series(10), "apple watch series 10 42mm solo gps")
        assert vk == "watch_series_10_42_aluminio_gps"
        assert "conectividade" not in assumed
        assert ev.get("cellular") == "negado"

    def test_a_palavra_no_texto_nao_promove_a_celular_sozinha(self):
        # The word alone does not upgrade to cellular without the LLM field.
        vk, assumed, _ev = _chave(_series(10), "apple watch series 10 con esim")
        assert vk.endswith("_gps")
        assert "conectividade" in assumed


class TestForaDeEscopoPeloTitulo:
    @pytest.mark.parametrize(
        "titulo",
        [
            "apple watch se 2023",
            "apple watch se 2a generacion",
            "vendo apple watch series 8 45mm",
            "apple watch series 9 impecable",
            "apple watch serie 6 nike",
            "apple watch 5 con correa",
        ],
    )
    def test_modelo_antigo_no_titulo_nem_vale_a_requisicao(self, titulo):
        assert _out_of_scope(titulo) is True

    @pytest.mark.parametrize(
        "titulo",
        [
            "apple watch seminuevo",
            "apple watch series 10 46mm",
            "apple watch serie 11 titanio",
            "apple watch ultra 2 impecable",
            "apple watch ultra",
            # no generation in the title: spend the request rather than lose a deal
            "apple watch con dos correas",
            # both mentioned: the in-scope one wins
            "apple watch series 10, cambio por series 8",
        ],
    )
    def test_titulo_que_segue_o_caminho_normal(self, titulo):
        assert _out_of_scope(titulo) is False

    def test_titulo_vazio_nao_explode(self):
        assert _out_of_scope(None) is False
        assert _out_of_scope("") is False


class TestSilencioDoEscopo:
    @pytest.mark.parametrize(
        "data",
        [
            {"linha": "se", "geracao": 2},
            {"linha": "se"},
            {"linha": "series", "geracao": 9},
            {"linha": "unknown"},
            {"linha": ""},
            {},
            # a future generation gets a key, so no warning
            {"linha": "series", "geracao": 13},
            {"linha": "ultra", "geracao": 5},
        ],
    )
    def test_modelo_fora_do_corte_sai_calado(self, data):
        assert _unknown_spec(data) is None

    def test_linha_desconhecida_aparece_no_painel(self):
        # A new Apple line must show up in the panel.
        assert _unknown_spec({"linha": "x"}) == "linha x"


class TestPrompt:
    def test_a_frase_dos_modelos_reais_e_derivada_do_catalogo(self):
        # The sentence is derived from the catalog.
        assert _frase_modelos_reais() == (
            "Series 10 (2024), Series 11 (2025), Series 12 (2026), Ultra (2022), "
            "Ultra 2 (2023), Ultra 3 (2025)"
        )

    def test_modelo_novo_no_catalogo_entra_na_frase_sozinho(self):
        frase = _frase_modelos_reais(series={12: (2026, (42, 46), ("aluminio",))}, ultra={4: 2026})
        assert frase == "Series 12 (2026), Ultra 4 (2026)"

    def test_o_prompt_afirma_que_os_modelos_existem(self):
        # The LLM may predate these models, so the prompt states that they exist.
        assert "EXISTEM" in _PROMPT_RULES
        assert _frase_modelos_reais() in _PROMPT_RULES
        assert "NAO recuse" in _PROMPT_RULES
        assert "ESPANHOL" in _PROMPT_RULES

    def test_o_prompt_manda_omitir_o_que_o_vendedor_nao_disser(self):
        assert "SO se o vendedor disser" in _PROMPT_RULES
        assert "OMITA" in _PROMPT_RULES

    def test_o_prompt_nao_manda_a_ia_recusar_o_que_o_codigo_decide(self):
        # Scope is decided by the code, not by the LLM refusing.
        assert "o sistema decide" in _PROMPT_RULES

    def test_campos_extras_do_schema(self):
        assert _EXTRA_FIELDS["linha"]["enum"] == ["series", "ultra", "se", "unknown"]
        assert _EXTRA_FIELDS["geracao"]["type"] == "integer"
        assert _EXTRA_FIELDS["caixa_mm"]["type"] == "integer"
        assert _EXTRA_FIELDS["material"]["enum"] == ["aluminio", "titanio", "unknown"]
        assert _EXTRA_FIELDS["cellular"]["type"] == "boolean"

    def test_o_prompt_e_ascii(self):
        # the prompt stays ASCII
        _PROMPT_RULES.encode("ascii")


class TestRecusaContraditoria:
    """The LLM may reject a new model across the whole batch."""

    def test_modelo_do_catalogo_recusado_volta_para_a_fila(self):
        assert (
            _denied_spec(
                {
                    "is_target": False,
                    "linha": "ultra",
                    "geracao": 3,
                    "inconsistencies": ["el apple watch ultra 3 no existe"],
                }
            )
            == "watch_ultra_3"
        )

    def test_recusa_correta_de_clone_nao_e_protegida(self):
        assert (
            _denied_spec(
                {
                    "is_target": False,
                    "linha": "unknown",
                    "inconsistencies": ["el smartwatch chino no existe como apple watch"],
                }
            )
            is None
        )

    def test_anuncio_aceito_nao_e_reavaliado(self):
        assert (
            _denied_spec(
                {
                    "is_target": True,
                    "linha": "series",
                    "geracao": 11,
                    "inconsistencies": ["el series 11 no existe"],
                }
            )
            is None
        )

    def test_negacao_longe_do_modelo_nao_conta(self):
        assert (
            _denied_spec(
                {
                    "is_target": False,
                    "linha": "series",
                    "geracao": 11,
                    "inconsistencies": [
                        "el numero de serie no existe en la base de datos, y aparte de "
                        "eso el vendedor dice que es un series 11"
                    ],
                }
            )
            is None
        )


class TestSinais:
    @pytest.mark.parametrize(
        "texto,flag",
        [
            ("pantalla rajada en la esquina", "pantalla_rota"),
            ("cristal frontal roto", "pantalla_rota"),
            ("bateria degradada, dura medio dia", "bateria_degradada"),
            ("salud de bateria al 72%", "bateria_degradada"),
            ("se vende sin correa", "sin_correa"),
            ("precintado sin abrir", "precintado_o_garantia"),
            ("con factura de la apple store", "precintado_o_garantia"),
            ("icloud bloqueado", "icloud_bloqueado"),
            ("no enciende", "no_enciende"),
            ("para piezas", "piezas"),
            ("se mojo en la piscina", "mojado"),
            ("se mojó en la piscina", "mojado"),
            ("se mojaron los dos relojes", "mojado"),
        ],
    )
    def test_sinal_afirmado(self, texto, flag):
        assert flag in _text_flags(texto)

    def test_a_negacao_nao_apaga_o_dano_por_agua(self):
        # `mojado` has no negation guard: "no enciende, se mojo" would lose it.
        assert "mojado" in _text_flags("no enciende, se mojó")
        assert "mojado" in _text_flags("nunca se mojó")

    @pytest.mark.parametrize(
        "texto,flag",
        [
            ("pantalla nunca rota", "pantalla_rota"),
            ("no tiene la bateria degradada", "bateria_degradada"),
            ("vendo sin factura", "precintado_o_garantia"),
        ],
    )
    def test_negacao_apaga_o_sinal(self, texto, flag):
        # "never broken" is a selling point.
        assert flag not in _text_flags(texto)

    def test_sin_correa_nao_leva_guarda_de_negacao(self):
        # Here the negation is the defect.
        assert "sin_correa" in _text_flags("apple watch series 10 sin correa original")

    def test_trinco_sem_lado_cai_na_tela(self):
        # Without a side, "roto" means the screen, the worst case.
        assert "pantalla_rota" in _text_flags("apple watch roto")

    def test_texto_vazio_nao_explode(self):
        assert _text_flags("") == []
        assert _text_flags(None) == []

    def test_a_flag_nao_entra_duas_vezes(self):
        flags = _text_flags("pantalla rota y cristal frontal rajado, tambien roto")
        assert flags.count("pantalla_rota") == 1

    @pytest.mark.parametrize(
        "texto",
        [
            "icloud bloqueado",
            "bloqueo de activacion",
            "no enciende",
            "para piezas",
            "esta mojado por dentro",
            "se mojo con la lluvia",
            "se mojó con la lluvia",
            "se mojaron con la lluvia",
            "se cayeron al agua",
            "solo caja",
            "solo cambio",
            "es una replica",
        ],
    )
    def test_defeito_grave_zera_pela_condicao(self, texto):
        assert _GRAVE_RX.search(texto)

    def test_pantalla_rota_nao_e_grave(self):
        # A cracked screen is a resale opportunity, so it must not zero the score.
        assert _GRAVE_RX.search("pantalla rota") is None


class TestPesos:
    def test_pesos_do_brief(self):
        assert _PESOS == {
            "pantalla_rota": -10,
            "bateria_degradada": -6,
            "sin_correa": -2,
            "precintado_o_garantia": 3,
        }

    def test_soma_dos_sinais(self):
        assert PROFILE.score_penalty({"flags": ["pantalla_rota", "sin_correa"]}) == -12

    def test_sinal_positivo_soma(self):
        assert PROFILE.score_penalty({"flags": ["precintado_o_garantia"]}) == 3

    def test_flag_grave_nao_pesa_duas_vezes(self):
        # Severe flags already zero the score through the condition.
        assert PROFILE.score_penalty({"flags": ["icloud_bloqueado", "no_enciende"]}) == 0

    def test_sem_flags(self):
        assert PROFILE.score_penalty({}) == 0.0

    def test_todo_peso_tem_flag_que_o_produz(self):
        # A weight for a flag never produced would be dead silently.
        for nome in _PESOS:
            assert nome in PRODUZIDAS, nome


class TestTabelaCompartilhada:
    def test_o_watch_usa_a_tabela_compartilhada(self):
        assert _GRAVE_RX is senales_es.GRAVE_RX
        for nome in _FLAGS:
            assert nome in senales_es.SINAIS, nome
        # `re` caches patterns, so the function's origin proves the single source.
        assert _text_flags_compartilhados.__qualname__ == (
            "construir_text_flags.<locals>.text_flags"
        )

    def test_os_sinais_proprios_nao_colidem_com_a_tabela(self):
        # A name in both places would be scored twice or shadowed.
        for nome in PROPRIAS:
            assert nome not in senales_es.SINAIS, nome

    def test_o_perfil_escolhe_o_seu_subconjunto(self):
        # The Watch has no Face ID.
        assert "face_id_inoperante" not in _FLAGS
        assert "face_id_inoperante" not in _text_flags("sin face id")


class TestGeracaoOmitidaPelaIA:
    """The LLM may leave `geracao` or the line blank although the text names it.

    The seller's text fills the gap when it names exactly one model.
    """

    @pytest.mark.parametrize(
        "linha,texto,esperado",
        [
            (
                "series",
                "Apple Watch Series 10 (GPS). En buen estado, fotos "
                "reales al final. Bateria al 98%.",
                "watch_series_10_42_aluminio_gps",
            ),
            (
                "series",
                "Apple Watch Series 10 46mm. Apple Watch Series 10 con caja de 46 mm.",
                "watch_series_10_42_aluminio_gps",
            ),
            (
                None,
                "Apple Watch Series 11 46mm gps gris espacial",
                "watch_series_11_42_aluminio_gps",
            ),
            (
                "series",
                "Apple Watch Series 12 GPS 46mm. Reloj apple watch series 12 gps de 46mm.",
                "watch_series_12_42_aluminio_gps",
            ),
            ("series", "Apple Watch S10 46mm", "watch_series_10_42_aluminio_gps"),
            (None, "Apple Watch Ultra 1 impecable 23/9/23", "watch_ultra_1"),
            (None, "Apple Watch Ultra 2 49mm", "watch_ultra_2"),
            ("ultra", "Apple Watch Ultra 2", "watch_ultra_2"),
            (None, "Apple Watch Ultra 1.ª Generación", "watch_ultra_1"),
            (None, "Apple Watch Ultra 49mm", "watch_ultra_1"),
        ],
    )
    def test_texto_preenche_a_geracao(self, linha, texto, esperado):
        # Only the generation comes from the text; the case falls back to the base.
        vk, _assumed, ev = _chave({"linha": linha}, texto.lower())
        assert vk == esperado
        assert ev.get("model") == "text"

    def test_caixa_da_ia_continua_valendo_com_a_geracao_do_texto(self):
        vk, _assumed, _ev = _chave(
            {"linha": "series", "caixa_mm": 46},
            "apple watch series 10 46mm. apple watch series 10 con caja de 46 mm.",
        )
        assert vk == "watch_series_10_46_aluminio_gps"

    @pytest.mark.parametrize(
        "linha,texto",
        [
            # SE is never inferred: out of scope, silent
            (None, "apple watch se 2 40mm"),
            ("se", "apple watch serie 10 se caja de 40 mm"),
            # two models in the text are ambiguous
            (
                "series",
                "apple watch series 11. reloj inteligente apple watch series 7 en color negro",
            ),
            (None, "apple watch series 9 ultra"),
            # a number that is not a generation
            (None, "apple watch 2 correas de regalo"),
            (None, "reloj apple impecable"),
        ],
    )
    def test_sem_modelo_unico_no_texto_continua_sem_chave(self, linha, texto):
        vk, _assumed, _ev = _chave({"linha": linha}, texto, "apple watch series 10")
        assert vk is None

    def test_series_antigo_nomeado_sai_calado(self):
        eff, _ev = _corroborate({"linha": "series"}, "apple watch series 8 45mm", "")
        assert WATCH.build_keys(eff)[0] is None
        # silent, not "incomplete catalog"
        assert WATCH.unknown_spec(eff) is None

    def test_ultra_inferido_le_a_geracao_com_as_guardas_do_ultra(self):
        # "Ultra, 2 correas" is not an Ultra 2
        vk, _assumed, _ev = _chave({"linha": None}, "apple watch ultra, 2 correas")
        assert vk == "watch_ultra_1"

    def test_prompt_manda_preencher_a_geracao_escrita(self):
        assert "PREENCHA" in _PROMPT_RULES


class TestCaixa46SemGeracao:
    """46 mm only exists from Series 10 on."""

    def test_46mm_sozinho_vira_series_10(self):
        eff, _ev = WATCH.corroborate({"linha": None, "geracao": None}, "apple watch 46 mm", "")
        variante, _fb, _ass = WATCH.build_keys(eff)
        assert variante.startswith("watch_series_10_46")

    @pytest.mark.parametrize(
        "texto",
        [
            "apple watch con correa de 46 mm",
            "apple watch 44mm correa 46 mm",
        ],
    )
    def test_correa_ou_outra_caixa_nao_conta(self, texto):
        eff, _ev = WATCH.corroborate({"linha": None, "geracao": None}, texto, "")
        assert WATCH.build_keys(eff)[0] is None

    def test_ultra_46mm_nao_vira_series(self):
        eff, _ev = WATCH.corroborate({"linha": None, "geracao": None}, "apple watch ultra 46mm", "")
        assert not (WATCH.build_keys(eff)[0] or "").startswith("watch_series")

    def test_series_9_46mm_segue_fora(self):
        eff, _ev = WATCH.corroborate(
            {"linha": None, "geracao": None}, "apple watch series 9 46mm", ""
        )
        assert WATCH.build_keys(eff)[0] is None
