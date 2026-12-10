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


def _series(geracao=10, **extra):
    """Minimal Series payload."""
    return {"linha": "series", "geracao": geracao, **extra}


class TestRegistro:
    def test_perfil_se_apresenta_como_apple_watch(self):
        assert PROFILE.key == "watch"
        assert PROFILE.display_name == "Apple Watch"
        assert PROFILE.noun == "Apple Watch"

    def test_preco_de_referencia_tem_piso_de_60_euros(self):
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
    def test_series_tem_ano_caixas_e_materiais(self):
        assert _SERIES == {
            10: (2024, (42, 46), ("aluminio", "titanio")),
            11: (2025, (42, 46), ("aluminio", "titanio")),
            12: (2026, (42, 46), ("aluminio", "titanio")),
        }

    def test_cada_ultra_tem_seu_ano_de_lancamento(self):
        assert _ULTRA == {1: 2022, 2: 2023, 3: 2025}

    def test_limites_e_valores_base_saem_do_catalogo(self):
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
    def test_modelo_dentro_do_escopo_e_normalizado(self, linha, geracao, esperado):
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

    def test_anuncio_completo_gera_chave_sem_nada_assumido(self):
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
    def test_chave_vira_rotulo_legivel(self, chave, rotulo):
        assert WATCH.label(chave) == rotulo

    def test_fallback_key_nao_vira_rotulo_quebrado(self):
        assert WATCH.label("watch_series_10") == "Apple Watch Series 10"

    def test_sem_chave_o_rotulo_ainda_diz_apple_watch(self):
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
    def test_sinal_escrito_no_texto_e_detectado(self, texto, flag):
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
    def test_tabela_de_pesos_de_cada_sinal(self):
        assert _PESOS == {
            "pantalla_rota": -10,
            "bateria_degradada": -6,
            "sin_correa": -2,
            "precintado_o_garantia": 3,
        }

    def test_penalidades_de_sinais_diferentes_somam(self):
        assert PROFILE.score_penalty({"flags": ["pantalla_rota", "sin_correa"]}) == -12

    def test_lacrado_ou_com_garantia_ganha_pontos(self):
        assert PROFILE.score_penalty({"flags": ["precintado_o_garantia"]}) == 3

    def test_flag_grave_nao_pesa_duas_vezes(self):
        # Severe flags already zero the score through the condition.
        assert PROFILE.score_penalty({"flags": ["icloud_bloqueado", "no_enciende"]}) == 0

    def test_sem_sinais_a_nota_nao_muda(self):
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
