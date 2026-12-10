"""Ray-Ban Meta profile tests (`app/products/rayban.py`).

Without proof of the generation in the text there is no key and no alert; the
listing is counted as "generation not declared".

Keys are `rayban_meta_{gen}_{frame}` (frame only with textual evidence) or
`rayban_meta_{gen}`. Lens and storage are not part of the key.
"""

import re
import subprocess
import sys
from pathlib import Path

import pytest

from app.products import senales_es
from app.products.base import get_profile, perfis_de_codigo, texto_forte
from app.products.rayban import (
    _ANO_POR_GERACAO,
    _ARMACOES,
    _EXTRA_FIELDS,
    _FLAGS,
    _GEN_MAX_CONHECIDA,
    _GEN_MIN,
    _GRAVE_RX,
    _LENTES,
    _PESOS,
    _PROMPT_RULES,
    _SINAIS_RAYBAN,
    PROFILE,
    _build_keys,
    _corroborate,
    _denied_spec,
    _label,
    _normalize,
    _out_of_scope,
    _text_flags,
    _text_flags_compartilhados,
    _unknown_spec,
)

RAIZ = Path(__file__).resolve().parents[1]

RAYBAN = get_profile("rayban")

# Flags this profile produces; lens flags are informative and have no table.
PROPRIAS = tuple(nome for nome, _rx, _guarda in _SINAIS_RAYBAN)
PRODUZIDAS = set(PROPRIAS) | set(_FLAGS)

SEM_GERACAO = "geração não declarada"


def _chave(data, strong="", weak=""):
    """From the LLM payload to the key, through corroboration."""
    eff, ev = _corroborate(data, strong, weak)
    fina, grossa, assumidos = _build_keys(eff)
    return fina, grossa, assumidos, ev


class TestRegistro:
    def test_identidade_do_perfil(self):
        assert PROFILE.key == "rayban"
        assert PROFILE.display_name == "Ray-Ban Meta"
        # Appending "s" to the display name would give "Ray-Ban Metas".
        assert PROFILE.display_name_plural == "Ray-Ban Meta"
        assert PROFILE.noun == "Ray-Ban Meta"
        assert PROFILE.example_url.startswith("https://es.wallapop.com/")

    def test_piso_de_preco(self):
        # 80 EUR: the default floor of 100 would drop valid comparables, such as a
        # gen 2 with a scratched lens.
        assert PROFILE.ref_price_floor_eur == 80

    def test_spec_props_do_wallapop(self):
        assert PROFILE.spec_props == ("brand", "model", "condition")

    def test_importar_o_pacote_basta_para_registrar(self):
        codigo = "import app.products as p; print(p.get_profile('rayban').key)"
        r = subprocess.run([sys.executable, "-c", codigo], cwd=RAIZ, capture_output=True, text=True)
        assert r.returncode == 0, r.stderr
        assert r.stdout.strip() == "rayban"

    def test_fecha_o_bloco_de_perfis(self):
        assert [p.key for p in perfis_de_codigo()] == [
            "generico",
            "iphone",
            "macbook",
            "ipad",
            "watch",
            "rayban",
            "veiculo",
        ]

    def test_hooks_ligados_no_perfil(self):
        assert PROFILE.corroborate is not None
        assert PROFILE.text_flags is not None
        assert PROFILE.grave_defect_rx is not None
        assert PROFILE.unknown_spec({}) == SEM_GERACAO
        assert PROFILE.out_of_scope("ray-ban stories") is True
        assert PROFILE.score_penalty({"flags": ["lente_rayada"]}) == -8
        assert PROFILE.build_keys({"geracao": 2})[1] == "rayban_meta_2"
        assert PROFILE.label("rayban_meta_2") == "Ray-Ban Meta gen 2"


class TestCatalogo:
    def test_corte_da_secao_2(self):
        assert _GEN_MIN == 2
        assert _GEN_MAX_CONHECIDA == 3

    def test_anos_do_brief(self):
        assert _ANO_POR_GERACAO == {1: 2023, 2: 2025, 3: 2026}

    def test_a_maior_conhecida_e_a_do_catalogo(self):
        # Catches a generation added to one table but not the other.
        assert max(_ANO_POR_GERACAO) == _GEN_MAX_CONHECIDA

    def test_armacoes_e_lentes_do_brief(self):
        assert _ARMACOES == ("wayfarer", "skyler", "headliner")
        assert _LENTES == ("sol", "transitions", "graduada", "clara")

    def test_o_storage_fica_fora(self):
        # Every Ray-Ban Meta has 32GB, so storage would only split the sample.
        assert "storage_gb" not in _EXTRA_FIELDS
        assert "storage" not in str(_EXTRA_FIELDS)
        fina, grossa, _a, _e = _chave(
            {"geracao": 2, "armacao": "wayfarer", "storage_gb": 32},
            "ray-ban meta gen 2 wayfarer 32gb",
        )
        assert fina == "rayban_meta_2_wayfarer"
        assert grossa == "rayban_meta_2"

    def test_campos_extras_do_brief(self):
        assert _EXTRA_FIELDS == {
            "geracao": {"type": "integer"},
            "armacao": {
                "type": "string",
                "enum": ["wayfarer", "skyler", "headliner", "unknown"],
            },
            "lente": {
                "type": "string",
                "enum": ["sol", "transitions", "graduada", "clara", "unknown"],
            },
        }


class TestNormalize:
    def test_geracao_no_corte(self):
        assert _normalize(2) == "rayban_meta_2"

    def test_geracao_futura_aceita_por_regra(self):
        # The catalog is open to future generations.
        assert _normalize(3) == "rayban_meta_3"
        assert _normalize(4) == "rayban_meta_4"

    @pytest.mark.parametrize("ger", [1, 0, -1])
    def test_abaixo_do_corte_sai_calado(self, ger):
        assert _normalize(ger) is None

    @pytest.mark.parametrize("ger", [None, "", "unknown", "dos", True])
    def test_lixo_nao_vira_chave(self, ger):
        assert _normalize(ger) is None

    def test_numero_em_texto_e_aceito(self):
        assert _normalize("2") == "rayban_meta_2"
        assert _normalize(2.0) == "rayban_meta_2"


class TestChaves:
    def test_a_armacao_com_eco_produz_a_fina(self):
        fina, grossa, assumidos, ev = _chave(
            {"geracao": 2, "armacao": "wayfarer"}, "ray-ban meta gen 2 wayfarer"
        )
        assert fina == "rayban_meta_2_wayfarer"
        assert grossa == "rayban_meta_2"
        assert assumidos == []
        assert ev.get("armacao") != "none"

    def test_sem_eco_de_armacao_a_chave_fica_na_grossa(self):
        # Most listings omit the frame, so it is not marked as assumed.
        fina, grossa, assumidos, ev = _chave({"geracao": 2}, "ray-ban meta gen 2")
        assert fina == grossa == "rayban_meta_2"
        assert assumidos == []
        assert ev.get("armacao") in (None, "none")

    def test_armacao_alegada_sem_eco_nao_entra_na_chave(self):
        # Without the seller's word the fine key would be a guess.
        fina, grossa, _a, ev = _chave(
            {"geracao": 2, "armacao": "headliner"}, "ray-ban meta gen 2 impecables"
        )
        assert fina == grossa == "rayban_meta_2"
        assert ev["armacao"] == "none"

    @pytest.mark.parametrize("armacao", ["wayfarer", "skyler", "headliner"])
    def test_toda_armacao_do_catalogo_ecoa(self, armacao):
        fina, _g, _a, _e = _chave(
            {"geracao": 2, "armacao": armacao}, f"ray-ban meta gen 2 {armacao}"
        )
        assert fina == f"rayban_meta_2_{armacao}"

    def test_armacao_fora_do_catalogo_cai_na_grossa(self):
        fina, grossa, _a, _e = _chave(
            {"geracao": 2, "armacao": "aviator"}, "ray-ban meta gen 2 aviator"
        )
        assert fina == grossa == "rayban_meta_2"

    def test_o_eco_da_armacao_vale_nos_atributos_estruturados(self):
        fina, _g, _a, ev = _chave(
            {"geracao": 2, "armacao": "skyler"}, "ray-ban meta gen 2", "skyler"
        )
        assert fina == "rayban_meta_2_skyler"
        assert ev.get("armacao") == "props"

    def test_sem_geracao_nao_ha_chave_nenhuma(self):
        fina, grossa, assumidos, _e = _chave({"armacao": "wayfarer"}, "gafas wayfarer")
        assert fina is None
        assert grossa is None
        assert assumidos == []


class TestEvidenciaDeGeracao:
    """Proven generation, or a counted silence."""

    @pytest.mark.parametrize(
        "texto",
        [
            "ray-ban meta gen 2 wayfarer",
            "ray-ban meta gen2",
            "ray-ban meta 2 gen",
            "ray-ban meta 2a gen",
            "ray-ban meta 2ª gen",
            "ray-ban meta 2a generacion",
            "ray-ban meta 2ª generación",
            "ray-ban meta segunda generacion",
            "ray-ban meta segunda generación",
            "gafas meta con video en 3K",
        ],
    )
    def test_as_formas_que_provam_a_gen_2(self, texto):
        # Only gen 2 records 3K video.
        _f, grossa, _a, ev = _chave({"geracao": 2}, texto)
        assert grossa == "rayban_meta_2"
        assert ev["geracao"] == "text"

    def test_sem_prova_nao_ha_chave_nem_alerta_e_o_painel_conta(self):
        data = {"geracao": 2, "is_target": True}
        fina, grossa, _a, ev = _chave(data, "gafas ray-ban meta como nuevas")
        assert fina is None and grossa is None
        assert ev["geracao"] == "none"
        # Counted, not silent: the listing may be the product we want.
        assert _unknown_spec({}) == SEM_GERACAO
        assert _unknown_spec({"geracao": None}) == SEM_GERACAO

    def test_o_contador_le_o_payload_EFETIVO(self):
        # `unknown_spec` receives the post-corroboration payload, not the raw one.
        # 1. The LLM claimed gen 2 with no evidence in the text.
        eff, _ev = _corroborate({"geracao": 2}, "gafas ray-ban meta como nuevas", "")
        assert _unknown_spec(eff) == SEM_GERACAO
        assert _unknown_spec({"geracao": 2}) is None  # the raw payload would miss it
        # 2. The LLM omitted the field but the text declares gen 1.
        eff, _ev = _corroborate({}, "ray-ban meta gen 1, las primeras", "")
        assert _unknown_spec(eff) is None
        assert _unknown_spec({}) == SEM_GERACAO  # the raw payload would count it

    def test_a_geracao_declarada_1_sai_calada(self):
        # Out of scope, so no warning.
        fina, grossa, _a, _e = _chave({"geracao": 1}, "ray-ban meta gen 1 wayfarer")
        assert fina is None and grossa is None
        assert _unknown_spec({"geracao": 1}) is None

    def test_a_gen_3_esta_preparada(self):
        _f, grossa, _a, ev = _chave({"geracao": 3}, "ray-ban meta gen 3 novedad")
        assert grossa == "rayban_meta_3"
        assert ev["geracao"] == "text"
        assert _unknown_spec({"geracao": 3}) is None

    @pytest.mark.parametrize(
        "texto,grossa",
        [
            # A number right after the name is the generation.
            ("Gafas Ray-Ban Meta 2", "rayban_meta_2"),
            ("Rayban meta 2 headliner", "rayban_meta_2"),
            ("Gafas Ray-Ban Meta Wayfarer 2", "rayban_meta_2"),
            ("Gafas Ray-Ban Meta 1 Negras Mate", None),
            ("Ray-Ban Meta Wayfarer 1  Con estuche , original", None),
        ],
    )
    def test_numero_nu_depois_do_nome_e_a_geracao(self, texto, grossa):
        _f, g, _a, _e = _chave({"geracao": 2}, texto)
        assert g == grossa

    @pytest.mark.parametrize(
        "texto",
        [
            "ray-ban meta, 2 pares disponibles",
            "ray-ban meta 2 unidades",
            "ray-ban meta 2 veces usadas",
            # A trade request is not about the advertised product.
            "gafas de sol color negro o cambio por rayban meta 2 translucidos",
        ],
    )
    def test_numero_nu_com_ruido_ou_troca_nao_cunha_geracao(self, texto):
        _f, grossa, _a, ev = _chave({"geracao": 2}, texto)
        assert grossa is None
        assert ev["geracao"] == "none"

    @pytest.mark.parametrize(
        "titulo,descricao,grossa",
        [
            # the model code printed on the temple
            ("Gafas Ray-Ban Meta Wayfarer RW4012", "", "rayban_meta_2"),
            ("Ray-Ban Meta Wayfarer Gen 3 RW4011", "", "rayban_meta_3"),
            ("Gafas Ray-Ban Meta Aviator", "Modelo RW4016 601/1M.", "rayban_meta_3"),
            ("Gafas Ray-Ban Meta G1 RW 4008", "", None),
            # RW4006 is gen 1 and beats an auto "segunda generacion":
            # the cheapest declared generation wins.
            (
                "Gafas Ray-Ban Meta Wayfarer Transition RW4006",
                "Gafas inteligentes Ray-Ban Meta de segunda generación.",
                None,
            ),
        ],
    )
    def test_o_codigo_do_modelo_prova_a_geracao(self, titulo, descricao, grossa):
        _f, g, _a, _e = _chave({"geracao": 2}, texto_forte(titulo, descricao))
        assert g == grossa

    @pytest.mark.parametrize(
        "texto,grossa",
        [
            # "1ra Generación" must not read as gen 2.
            ("Ray-Ban Meta 1ra Generación", None),
            ("RAY BAN WAYFARER META 1th GENERACIÓN", None),
            ("Ray-Ban Meta Smart Glasses (1.ª generación) - Transitions", None),
            ("Gafas Ray-Ban Meta 2da Generación", "rayban_meta_2"),
            ("Ray-Ban Meta Wayfarer Generación 2", "rayban_meta_2"),
            ("Ray-Ban Meta gen. 2", "rayban_meta_2"),
            ("Gafas inteligentes Ray-Ban Meta Wayfarer de tercera generación", "rayban_meta_3"),
        ],
    )
    def test_as_grafias_do_ordinal(self, texto, grossa):
        _f, g, _a, _e = _chave({"geracao": 2}, texto)
        assert g == grossa

    def test_a_lente_g15_nao_e_geracao(self):
        _f, grossa, _a, _e = _chave({"geracao": 2}, "ray-ban meta lentes g15 verdes")
        assert grossa is None

    def test_a_pausa_entre_titulo_e_descricao_segura_o_numeral(self):
        # Joining the fields with a space would turn "gen" + "2 pares" into "gen 2".
        forte = texto_forte("Gafas Ray-Ban Meta ultima gen", "2 pares disponibles")
        _f, grossa, _a, _e = _chave({"geracao": 2}, forte)
        assert grossa is None

    def test_ruido_apos_o_numeral_nao_prova_a_geracao(self):
        _f, grossa, _a, _e = _chave(
            {"geracao": 2}, "gafas ray-ban meta ultima gen 2 unidades disponibles"
        )
        assert grossa is None

    def test_a_prosa_apos_o_numeral_continua_valendo(self):
        # A blocklist, since sellers write free prose after the model name.
        for texto in (
            "ray-ban meta gen 2 impecables",
            "ray-ban meta gen 2 como nuevas",
            "ray-ban meta gen 2 con caja",
        ):
            _f, grossa, _a, _e = _chave({"geracao": 2}, texto)
            assert grossa == "rayban_meta_2", texto

    def test_o_texto_manda_quando_a_ia_omite(self):
        _f, grossa, _a, ev = _chave({}, "vendo ray-ban meta segunda generacion")
        assert grossa == "rayban_meta_2"
        assert ev["geracao"] == "text"

    def test_o_texto_manda_quando_a_ia_erra_para_cima(self):
        # Text beats the LLM: measuring a gen 1 against the gen 2 median is costly.
        _f, grossa, _a, _e = _chave({"geracao": 2}, "ray-ban meta gen 1, las primeras")
        assert grossa is None

    def test_duas_geracoes_no_texto_ficam_na_mais_barata(self):
        # Two generations in the text prove neither, so the cheaper one wins.
        _f, grossa, _a, _e = _chave({"geracao": 3}, "ray-ban meta gen 2, cambio por gen 3")
        assert grossa == "rayban_meta_2"

    @pytest.mark.parametrize(
        "texto",
        [
            "ray-ban meta, OJO: no son las gen 2",
            "no es la gen 2, es la anterior",
            "no son gen 2",
            "estas no son las gen 2",
        ],
    )
    def test_a_negacao_na_mesma_frase_apaga_a_geracao(self, texto):
        # A negated mention from a gen 1 seller must not declare gen 2.
        _f, grossa, _a, ev = _chave({"geracao": 2}, texto)
        assert grossa is None
        assert ev["geracao"] == "none"

    @pytest.mark.parametrize(
        "texto",
        [
            # punctuation ends the negation
            "no dudes en preguntar, son las gen 2",
            "no tienen garantia. son las gen 2",
            # negation of something else, too far to apply
            "no incluye estuche pero son gen 2",
        ],
    )
    def test_a_negacao_de_outra_ideia_nao_apaga_a_geracao(self, texto):
        # A short window keeps the negation guard from eating valid listings.
        _f, grossa, _a, _e = _chave({"geracao": 2}, texto)
        assert grossa == "rayban_meta_2"

    def test_a_guarda_de_negacao_nao_alcanca_a_recusa_contraditoria(self):
        # There the whole phrase is a negation, so the guard must not apply.
        assert (
            _denied_spec({"is_target": False, "inconsistencies": ["no existen las gen 2"]})
            == "rayban_meta_2"
        )

    def test_os_atributos_estruturados_nao_cunham_geracao(self):
        # The platform field is auto-filled, so only the seller's text counts.
        _f, grossa, _a, ev = _chave({"geracao": 2}, "gafas ray-ban meta", "gen 2")
        assert grossa is None
        assert ev["geracao"] == "none"


class TestGrafiasDaMarca:
    """Every spelling of the brand lands in the same key family.

    The key is built from the catalog generation, never from the brand name.
    """

    @pytest.mark.parametrize(
        "texto",
        [
            "gafas ray-ban meta gen 2",
            "gafas rayban meta gen 2",
            "gafas meta rayban gen 2",
            "gafas meta ray-ban gen 2",
            "meta ray ban gen 2",
            "Ray-Ban Meta 2ª gen",
            "RAYBAN META GEN 2",
        ],
    )
    def test_toda_grafia_chega_na_mesma_chave(self, texto):
        _f, grossa, _a, _e = _chave({"geracao": 2}, texto)
        assert grossa == "rayban_meta_2"

    def test_a_grafia_nao_muda_a_chave_fina(self):
        chaves = {
            _chave({"geracao": 2, "armacao": "wayfarer"}, texto)[0]
            for texto in (
                "gafas ray-ban meta gen 2 wayfarer",
                "gafas meta rayban gen 2 wayfarer",
                "meta ray ban gen 2 wayfarer",
            )
        }
        assert chaves == {"rayban_meta_2_wayfarer"}


class TestLente:
    @pytest.mark.parametrize(
        "texto,flag",
        [
            ("gafas de sol ray-ban meta", "lente_sol"),
            ("lentes transitions incluidas", "lente_transitions"),
            ("con lentes graduadas", "lente_graduada"),
            ("lentes claras de interior", "lente_clara"),
        ],
    )
    def test_a_lente_com_eco_vira_flag(self, texto, flag):
        assert flag in _text_flags(texto)

    def test_a_lente_nunca_entra_na_chave(self):
        # Splitting by frame and lens would leave every variant short of comparables.
        fina, grossa, _a, _e = _chave(
            {"geracao": 2, "armacao": "wayfarer", "lente": "transitions"},
            "ray-ban meta gen 2 wayfarer con lentes transitions",
        )
        assert fina == "rayban_meta_2_wayfarer"
        assert grossa == "rayban_meta_2"

    def test_a_lente_alegada_sem_eco_e_descartada(self):
        eff, ev = _corroborate({"geracao": 2, "lente": "graduada"}, "ray-ban meta gen 2", "")
        assert eff["lente"] is None
        assert ev["lente"] == "none"

    def test_a_lente_nao_pesa(self):
        # informative flag: shown in the alert, weight 0
        assert PROFILE.score_penalty({"flags": ["lente_sol", "lente_transitions"]}) == 0


class TestRotulo:
    @pytest.mark.parametrize(
        "chave,rotulo",
        [
            ("rayban_meta_2_wayfarer", "Ray-Ban Meta gen 2 Wayfarer"),
            ("rayban_meta_2_skyler", "Ray-Ban Meta gen 2 Skyler"),
            ("rayban_meta_2_headliner", "Ray-Ban Meta gen 2 Headliner"),
            ("rayban_meta_2", "Ray-Ban Meta gen 2"),
            ("rayban_meta_3", "Ray-Ban Meta gen 3"),
        ],
    )
    def test_rotulo_humano(self, chave, rotulo):
        assert _label(chave) == rotulo

    @pytest.mark.parametrize(
        "chave", [None, "", "rayban_meta", "rayban_meta_2_aviator", "watch_ultra_2"]
    )
    def test_chave_estranha_nao_vira_excecao_dentro_da_notificacao(self, chave):
        # Matching the whole shape keeps old stored keys from crashing the label.
        assert _label(chave) == "Ray-Ban Meta nao identificado"


class TestForaDeEscopo:
    @pytest.mark.parametrize(
        "titulo",
        [
            "Ray-Ban Stories originales",
            "gafas ray-ban stories 2021",
            "Ray-Ban Display nuevas",
            "Oakley Meta Vanguard",
            "oakley meta hstn",
        ],
    )
    def test_produto_irmao_morre_no_titulo(self, titulo):
        # Other products: not worth the detail request.
        assert _out_of_scope(titulo) is True

    @pytest.mark.parametrize(
        "titulo",
        [
            "Ray-Ban Meta gen 2 wayfarer",
            "gafas meta rayban segunda generacion",
            "Ray-Ban Meta 32GB",
            "",
        ],
    )
    def test_o_anuncio_do_produto_segue(self, titulo):
        assert _out_of_scope(titulo) is False

    def test_qualquer_mencao_mata_mesmo_com_a_gen_2_no_titulo(self):
        # Anyone selling a gen 2 does not write "stories" in the title.
        assert _out_of_scope("Ray-Ban Stories, no son las gen 2") is True

    def test_o_titulo_nulo_nao_explode(self):
        assert _out_of_scope(None) is False


class TestRecusaContraditoria:
    """The catalog is the source of truth, not the LLM's training cutoff."""

    def test_a_gen_2_negada_volta_para_a_fila(self):
        assert (
            _denied_spec(
                {
                    "is_target": False,
                    "geracao": 2,
                    "inconsistencies": ["las gen 2 no existen, es un modelo inventado"],
                }
            )
            == "rayban_meta_2"
        )

    def test_a_gen_futura_negada_tambem(self):
        assert (
            _denied_spec(
                {
                    "is_target": False,
                    "geracao": 3,
                    "inconsistencies": ["la gen 3 no existe todavia"],
                }
            )
            == "rayban_meta_3"
        )

    def test_a_negacao_longe_da_geracao_nao_conta(self):
        # Without a window, a correct refusal would read as a contradiction.
        assert (
            _denied_spec(
                {
                    "is_target": False,
                    "geracao": 2,
                    "inconsistencies": [
                        "el numero de serie no existe en la base de datos, y ademas de "
                        "eso el vendedor dice que son las gen 2"
                    ],
                }
            )
            is None
        )

    def test_recusa_sem_negacao_de_modelo_nao_conta(self):
        # That refusal is correct: protecting it would defend replicas.
        assert (
            _denied_spec(
                {
                    "is_target": False,
                    "geracao": 2,
                    "inconsistencies": ["estas gafas no son ray-ban meta, son una copia"],
                }
            )
            is None
        )

    def test_anuncio_aceito_nao_passa_pela_trava(self):
        assert (
            _denied_spec(
                {"is_target": True, "geracao": 2, "inconsistencies": ["la gen 2 no existe"]}
            )
            is None
        )

    def test_sem_inconsistencies_nao_explode(self):
        assert _denied_spec({"is_target": False, "geracao": 2}) is None
        assert _denied_spec({"is_target": False}) is None


class TestSinais:
    @pytest.mark.parametrize(
        "texto,flag",
        [
            ("lentes rayadas por el uso", "lente_rayada"),
            ("cristal arañado", "lente_rayada"),
            ("lente rayada en el borde", "lente_rayada"),
            # reversed word order
            ("tiene arañazos en el cristal", "lente_rayada"),
            ("con rayas... arañazos en las lentes", "lente_rayada"),
            # filler words between noun and defect
            ("el cristal tiene arañazos", "lente_rayada"),
            ("lentes con arañazos", "lente_rayada"),
            ("cristal con arañazos leves", "lente_rayada"),
            ("tiene una raya en la lente", "lente_rayada"),
            ("las lentes estan un poco rayadas", "lente_rayada"),
            ("bisagra floja, se abre sola", "bisagra_floja"),
            ("bisagra rota", "bisagra_floja"),
            ("bateria degradada, dura una hora", "bateria_degradada"),
            ("salud de bateria al 70%", "bateria_degradada"),
            ("se venden sin estuche", "sin_estuche"),
            ("sin funda de carga", "sin_estuche"),
            ("precintado sin abrir", "precintado_o_garantia"),
            ("con factura y garantia de 2 años", "precintado_o_garantia"),
            ("no enciende", "no_enciende"),
            ("para piezas", "piezas"),
            ("se mojaron en la playa", "mojado"),
        ],
    )
    def test_sinal_afirmado(self, texto, flag):
        assert flag in _text_flags(texto)

    @pytest.mark.parametrize(
        "texto,flag",
        [
            ("sin lentes rayadas, impecables", "lente_rayada"),
            ("sin arañazos en el cristal", "lente_rayada"),
            # the filler must not swallow the negation
            ("lentes sin rayas ni arañazos", "lente_rayada"),
            ("cristal sin ninguna raya", "lente_rayada"),
            ("la bisagra no esta floja", "bisagra_floja"),
            ("no tiene la bateria degradada", "bateria_degradada"),
            ("se venden sin factura", "precintado_o_garantia"),
        ],
    )
    def test_negacao_apaga_o_sinal(self, texto, flag):
        assert flag not in _text_flags(texto)

    def test_sin_estuche_nao_leva_guarda_de_negacao(self):
        # Here the negation is the defect: the case is the charger.
        assert "sin_estuche" in _text_flags("ray-ban meta gen 2, sin estuche de carga")

    @pytest.mark.parametrize(
        "texto",
        [
            "no enciende",
            "para piezas",
            "se mojaron por dentro",
            "solo caja",
            "solo cambio",
            "es una replica 1:1",
            "copia exacta de las ray-ban meta",
        ],
    )
    def test_defeito_grave_zera_pela_condicao(self, texto):
        # Replicas are common and look like bargains.
        assert _GRAVE_RX.search(texto)

    def test_lente_rayada_nao_e_grave(self):
        # A scratched lens is a discount, not a rejection.
        assert _GRAVE_RX.search("lentes rayadas") is None

    def test_texto_vazio_nao_explode(self):
        assert _text_flags("") == []
        assert _text_flags(None) == []

    def test_a_flag_nao_entra_duas_vezes(self):
        # Two patterns for one flag must not double the weight.
        flags = _text_flags("lentes rayadas y arañazos en el cristal")
        assert flags.count("lente_rayada") == 1

    @pytest.mark.parametrize(
        "texto",
        [
            "cristal impecable",
            "lentes impecables, como nuevas",
            "cristal original de ray-ban",
            # the comma stops the filler: the case is scratched, not the lens
            "lentes de sol, la funda de carga esta rayada",
            # no comma, but beyond the three-word budget
            "lentes de sol y la funda de carga esta rayada",
        ],
    )
    def test_frase_inocente_nao_vira_lente_rayada(self, texto):
        assert "lente_rayada" not in _text_flags(texto)

    def test_o_sinal_e_procurado_em_maiuscula_tambem(self):
        assert "bisagra_floja" in _text_flags("BISAGRA FLOJA, se vende asi")


class TestPesos:
    def test_pesos_do_brief(self):
        assert _PESOS == {
            "lente_rayada": -8,
            "bisagra_floja": -6,
            "bateria_degradada": -6,
            "sin_estuche": -3,
            "precintado_o_garantia": 3,
        }

    def test_soma_dos_sinais(self):
        assert PROFILE.score_penalty({"flags": ["lente_rayada", "sin_estuche"]}) == -11

    def test_sinal_positivo_soma(self):
        assert PROFILE.score_penalty({"flags": ["precintado_o_garantia"]}) == 3

    def test_flag_grave_nao_pesa_duas_vezes(self):
        # Severe flags already zero the score through the condition.
        assert PROFILE.score_penalty({"flags": ["no_enciende", "piezas"]}) == 0

    def test_todo_peso_tem_flag_que_o_produz(self):
        # A weight for a flag never produced would be dead silently.
        for nome in _PESOS:
            assert nome in PRODUZIDAS, nome


class TestTabelaCompartilhada:
    """One source of Spanish signals for the Apple profiles and these glasses."""

    def test_usa_a_tabela_compartilhada(self):
        assert _GRAVE_RX is senales_es.GRAVE_RX
        for nome in _FLAGS:
            assert nome in senales_es.SINAIS, nome
        assert _text_flags_compartilhados.__qualname__ == (
            "construir_text_flags.<locals>.text_flags"
        )

    def test_os_sinais_proprios_nao_colidem_com_a_tabela(self):
        # A name in both places would be scored twice or shadowed.
        for nome in PROPRIAS:
            assert nome not in senales_es.SINAIS, nome

    def test_a_bateria_degradada_mudou_para_a_tabela_compartilhada(self):
        from app.products import watch

        assert "bateria_degradada" in senales_es.SINAIS
        assert "bateria_degradada" in _FLAGS
        assert "bateria_degradada" in watch._FLAGS
        assert "bateria_degradada" not in [n for n, _r, _g in watch._SINAIS_WATCH]
        assert "bateria_degradada" in watch._text_flags("bateria degradada")

    def test_o_perfil_escolhe_o_seu_subconjunto(self):
        # No Face ID, iCloud or phone screen on glasses.
        for nome in ("face_id_inoperante", "icloud_bloqueado", "pantalla_rota"):
            assert nome not in _FLAGS, nome
        assert _text_flags("sin face id, pantalla rota") == []

    def test_flag_nova_na_tabela_compartilhada_nao_vaza(self, monkeypatch):
        # A flag added for another product must not change this profile.
        import importlib

        from app.products import rayban

        tabela = dict(senales_es.SINAIS)
        tabela["teclado_roto"] = ((re.compile(r"teclado\s*rot"), True),)
        monkeypatch.setattr(senales_es, "SINAIS", tabela)
        try:
            recarregado = importlib.reload(rayban)
            assert "teclado_roto" not in recarregado._FLAGS
            assert recarregado._text_flags("teclado roto") == []
        finally:
            monkeypatch.undo()
            importlib.reload(rayban)


class TestPrompt:
    def test_afirma_que_a_gen_2_existe(self):
        # The LLM may predate the product, so the prompt states that it exists.
        assert "gen 3 (2026) EXISTEM" in _PROMPT_RULES
        assert "gen 4 ou maior e REAL quando anunciada" in _PROMPT_RULES
        assert "NUNCA registre em `inconsistencies` que a gen 2 ou a gen 3" in (_PROMPT_RULES)

    def test_manda_omitir_a_geracao_nao_declarada(self):
        # Guessing the generation from date or price would build an unproven key.
        assert "NAO deduza pela data nem pelo preco" in _PROMPT_RULES
        assert "OMITA o campo" in _PROMPT_RULES

    def test_avisa_do_espanhol_e_dos_produtos_irmaos(self):
        assert "ESPANHOL" in _PROMPT_RULES
        for irmao in ("Ray-Ban Stories", "Ray-Ban Display", "Oakley Meta"):
            assert irmao in _PROMPT_RULES

    def test_reforca_a_praga_da_replica(self):
        assert "REPLICA" in _PROMPT_RULES

    def test_o_prompt_esta_ligado_no_perfil(self):
        assert PROFILE.prompt_rules is _PROMPT_RULES
        assert PROFILE.extra_fields is _EXTRA_FIELDS

    def test_sem_travessao_no_prompt(self):
        # the prompt goes to the LLM without typographic dashes
        assert "—" not in _PROMPT_RULES and "–" not in _PROMPT_RULES
