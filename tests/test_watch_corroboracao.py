"""Apple Watch: what the AI claims only counts when the ad text backs it up."""

import pytest

from app.products.watch import (
    _PROMPT_RULES,
    _ULTRA_MAX_CONHECIDO,
    _corroborate,
    _denied_spec,
)
from tests.test_watch import WATCH, _series


def _chave(data, strong, weak=""):
    """From the LLM payload to the key, through corroboration."""
    eff, ev = _corroborate(data, strong, weak)
    variante, _fallback, assumidos = WATCH.build_keys(eff)
    return variante, assumidos, ev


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
        from app.products.watch import _geracoes_ultra_no_texto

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

    @pytest.mark.parametrize(
        "texto",
        [
            # 46mm costs more, so it needs the seller's word.
            "apple watch series 10 impecable",
            # The unit is what separates a case size from a price.
            "apple watch series 10, 46 euros menos que en tienda",
            # Straps are also sized in mm and must not set the case size.
            "apple watch series 10 42mm, incluyo correa de 46 mm de regalo",
        ],
        ids=[
            "caixa-sem-eco-cai-para-42",
            "preco-colado-na-geracao-nao-prova-a-caixa",
            "correa-de-outro-tamanho-nao-prova-a-caixa",
        ],
    )
    def test_caixa_de_46_sem_prova_no_texto_cai_para_42(self, texto):
        vk, assumed, ev = _chave(_series(10, caixa_mm=46), texto)
        assert vk.startswith("watch_series_10_42_")
        assert "caixa" in assumed
        assert ev.get("caixa_mm") == "none"

    @pytest.mark.parametrize(
        "caixa_alegada, texto",
        [
            (46, "apple watch series 10 impecable, envio 46 euros"),
            # Two sizes in the listing are ambiguous, even for the LLM's claim.
            (42, "apple watch series 10 42mm, incluyo correa de 46 mm de regalo"),
        ],
        ids=[
            "numero-longe-da-geracao-nao-prova-a-caixa",
            "dois-tamanhos-no-texto-nao-provam-nem-o-alegado",
        ],
    )
    def test_numero_solto_ou_dois_tamanhos_deixam_a_caixa_assumida(self, caixa_alegada, texto):
        vk, assumed, _ev = _chave(_series(10, caixa_mm=caixa_alegada), texto)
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
    def test_titanio_sem_prova_no_texto_cai_para_aluminio(self):
        vk, assumed, ev = _chave(_series(10, material="titanio"), "apple watch series 10 negro")
        assert "_aluminio_" in vk
        assert "material" in assumed
        assert ev.get("material") == "none"

    @pytest.mark.parametrize(
        "material, texto, trecho_da_chave",
        [
            ("titanio", "apple watch series 10 titanio natural", "_titanio_"),
            # Aluminum is the base, but a written material is not "assumed".
            ("aluminio", "apple watch series 10 aluminio medianoche", "_aluminio_"),
        ],
        ids=[
            "titanio-com-eco-entra-na-chave",
            "aluminio-tambem-precisa-de-eco-para-nao-ser-assumido",
        ],
    )
    def test_material_escrito_no_texto_entra_na_chave_sem_ser_assumido(
        self, material, texto, trecho_da_chave
    ):
        vk, assumed, _ev = _chave(_series(10, material=material), texto)
        assert trecho_da_chave in vk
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
    def test_celular_escrito_no_texto_entra_na_chave(self, texto):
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

    @pytest.mark.parametrize(
        "aceito, inconsistencia",
        [
            (True, "el series 11 no existe"),
            (
                False,
                (
                    "el numero de serie no existe en la base de datos, y aparte de "
                    "eso el vendedor dice que es un series 11"
                ),
            ),
        ],
        ids=["anuncio-aceito-nao-e-reavaliado", "negacao-longe-do-modelo-nao-conta"],
    )
    def test_recusa_sem_contradicao_nao_e_protegida(self, aceito, inconsistencia):
        assert (
            _denied_spec(
                {
                    "is_target": aceito,
                    "linha": "series",
                    "geracao": 11,
                    "inconsistencies": [inconsistencia],
                }
            )
            is None
        )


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
