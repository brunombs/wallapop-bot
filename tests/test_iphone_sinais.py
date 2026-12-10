"""Depreciation signals of the iPhone profile, in Spanish.

Patterns are in Spanish because Spanish sellers write the listings. The trail
runs over title plus the full description: the AI only sees the first 700
characters, and "ojo: face id no funciona" often comes later.
"""

import importlib
import re

import pytest

from app.products import senales_es
from app.products.base import get_profile
from app.products.iphone import _FLAGS, _GRAVE_RX, _PESOS, _text_flags

IPHONE = get_profile("iphone")


class TestSubconjuntoDoPerfil:
    """The Spanish table is shared, but the profile picks its subset.

    Inheriting the whole table would make the iPhone adopt every flag written
    for Watch or Ray-Ban without anyone touching iphone.py.
    """

    def test_o_iphone_pina_as_proprias_flags(self):
        assert _FLAGS == (
            "icloud_bloqueado",
            "imei_bloqueado",
            "no_enciende",
            "piezas",
            "mojado",
            "face_id_inoperante",
            "pantalla_cambiada",
            "pantalla_rota",
            "trasera_rota",
            "camara_o_audio",
            "bateria_cambiada",
            "precintado_o_garantia",
        )

    def test_toda_flag_do_perfil_existe_na_tabela(self):
        for nome in _FLAGS:
            assert nome in senales_es.SINAIS, nome

    def test_flag_nova_na_tabela_compartilhada_nao_vaza(self, monkeypatch):
        # A flag for another product enters the shared table and the iPhone
        # must stay exactly the same.
        from app.products import iphone

        tabela = dict(senales_es.SINAIS)
        tabela["lente_rayada"] = ((re.compile(r"lente\s*rayad"), True),)
        monkeypatch.setattr(senales_es, "SINAIS", tabela)
        try:
            recarregado = importlib.reload(iphone)
            assert "lente_rayada" not in recarregado._FLAGS
            assert recarregado._text_flags("lente rayada") == []
        finally:
            # Restore the module (and the profile registry) to its code state.
            monkeypatch.undo()
            importlib.reload(iphone)


class TestGrave:
    """The short list of what zeroes the score: everything else is a discount,
    since a recoverable defect is a resale opportunity."""

    @pytest.mark.parametrize(
        "matador",
        [
            "icloud bloqueado",
            "cuenta de apple del anterior dueno",
            "bloqueo de activacion",
            "no tengo la contrasena",
            "imei bloqueado",
            "imei reportado",
            "bloqueado por la operadora",
            "robado",
            "no enciende",
            "no da imagen",
            "para piezas",
            "solo piezas",
            "despiece",
            "mojado",
            # The same phrase in singular or plural must land in the same score
            # class.
            "se mojo por dentro",
            "se mojó en la piscina",
            "se mojaron por dentro",
            "oxidado",
            "dano por agua",
            "se cayo al agua",
            "se cayeron al agua",
            "replica",
            "clon",
            "copia exacta",
            "1:1",
            "solo la caja",
            "solo caja",
            "solo cambio",
            "permuto solo",
        ],
    )
    def test_frase_de_defeito_grave_e_reconhecida(self, matador):
        assert _GRAVE_RX.search(matador), matador

    @pytest.mark.parametrize(
        "recuperavel",
        [
            "pantalla rota",
            "cristal frontal rajado",
            "trasera agrietada",
            "pantalla cambiada",
            "bateria cambiada",
            "face id no funciona",
        ],
    )
    def test_o_que_nao_zera(self, recuperavel):
        # A discount, not a veto.
        assert not _GRAVE_RX.search(recuperavel), recuperavel

    @pytest.mark.parametrize(
        "singular,plural",
        [
            ("se mojo por dentro", "se mojaron por dentro"),
            ("se mojó por dentro", "se mojaron por dentro"),
            ("se cayo al agua", "se cayeron al agua"),
        ],
    )
    def test_singular_e_plural_caem_na_mesma_classe(self, singular, plural):
        # Singular and plural water-damage phrases must both zero the score.
        assert bool(_GRAVE_RX.search(singular)) is bool(_GRAVE_RX.search(plural))
        assert _GRAVE_RX.search(singular)


class TestFlagsDeTexto:
    @pytest.mark.parametrize(
        "texto,flag",
        [
            ("icloud bloqueado", "icloud_bloqueado"),
            ("tiene la cuenta del dueno anterior", "icloud_bloqueado"),
            ("no tengo la contrasena", "icloud_bloqueado"),
            ("bloqueo de activacion", "icloud_bloqueado"),
            ("imei reportado", "imei_bloqueado"),
            ("bloqueado por la operadora", "imei_bloqueado"),
            ("solo funciona con sim extranjera", "imei_bloqueado"),
            ("no enciende", "no_enciende"),
            ("no arranca", "no_enciende"),
            ("sin imagen", "no_enciende"),
            ("para piezas", "piezas"),
            ("despiece completo", "piezas"),
            ("se mojo en la playa", "mojado"),
            ("se mojó en la playa", "mojado"),
            ("se mojaron los dos", "mojado"),
            ("se cayo al agua", "mojado"),
            ("se cayeron al agua", "mojado"),
            ("face id no funciona", "face_id_inoperante"),
            ("sin face id", "face_id_inoperante"),
            ("face id estropeado", "face_id_inoperante"),
            ("face id no reconoce", "face_id_inoperante"),
            ("pantalla cambiada", "pantalla_cambiada"),
            ("pantalla no original", "pantalla_cambiada"),
            ("pantalla generica", "pantalla_cambiada"),
            ("aviso de pieza desconocida", "pantalla_cambiada"),
            ("pantalla incell", "pantalla_cambiada"),
            ("sin true tone", "pantalla_cambiada"),
            ("no funciona el true tone", "pantalla_cambiada"),
            ("pantalla rota pero funciona todo", "pantalla_rota"),
            ("cristal frontal rajado", "pantalla_rota"),
            ("tiene una grieta en la pantalla", "pantalla_rota"),
            ("cristal trasero roto", "trasera_rota"),
            ("trasera agrietada", "trasera_rota"),
            ("tapa rajada", "trasera_rota"),
            ("camara borrosa", "camara_o_audio"),
            ("microfono no funciona", "camara_o_audio"),
            ("altavoz bajo", "camara_o_audio"),
            ("auricular no va", "camara_o_audio"),
            ("bateria cambiada", "bateria_cambiada"),
            ("bateria no original", "bateria_cambiada"),
            ("precintado a estrenar", "precintado_o_garantia"),
            ("sin abrir", "precintado_o_garantia"),
            ("con applecare", "precintado_o_garantia"),
            ("garantia apple hasta diciembre", "precintado_o_garantia"),
            ("con factura de compra", "precintado_o_garantia"),
        ],
    )
    def test_reconhece_a_redacao_do_anuncio(self, texto, flag):
        assert flag in _text_flags(texto)

    @pytest.mark.parametrize(
        "texto,flag",
        [
            ("pantalla nunca cambiada, original de fabrica", "pantalla_cambiada"),
            ("no es pantalla cambiada", "pantalla_cambiada"),
            ("sin grieta en la pantalla", "pantalla_rota"),
            ("sin tapa rota ni golpes", "trasera_rota"),
            ("no precintado, abierto para probar", "precintado_o_garantia"),
            ("sin garantia apple", "precintado_o_garantia"),
        ],
    )
    def test_negacao_nao_vira_defeito(self, texto, flag):
        # The biggest risk here: "pantalla nunca cambiada" is a selling point,
        # and reading it as a defect would reject the good listing.
        assert flag not in _text_flags(texto)

    def test_a_negacao_que_e_o_proprio_defeito_flagra(self):
        # The guard does not apply when the defect is the negation: "no
        # enciende" and "sin true tone" start with a negation and are the signal.
        assert "no_enciende" in _text_flags("ojo: no enciende")
        assert "pantalla_cambiada" in _text_flags("sin true tone")

    @pytest.mark.parametrize(
        "texto", ["true tone funcionando perfecto", "pantalla original con true tone"]
    )
    def test_true_tone_presente_e_argumento_de_venda(self, texto):
        assert "pantalla_cambiada" not in _text_flags(texto)

    def test_flag_com_dois_padroes_nao_duplica(self):
        # `pantalla_cambiada` has two entries (with and without guard); without
        # dedup this would discount 24 points instead of 12.
        assert _text_flags("pantalla cambiada y sin true tone").count("pantalla_cambiada") == 1

    def test_trinco_sem_lado_vai_para_a_pantalla(self):
        # No side declared means assume the worst (screen, -8): over-discounting
        # costs one alert, under-discounting costs a wrong one.
        assert "pantalla_rota" in _text_flags("movil con el cristal roto")
        assert "pantalla_rota" in _text_flags("esta rajado en una esquina")

    def test_trinco_com_lado_nao_conta_duas_vezes(self):
        flags = _text_flags("cristal trasero roto")
        assert "trasera_rota" in flags
        assert "pantalla_rota" not in flags

    def test_trinco_generico_negado_nao_flagra(self):
        assert "pantalla_rota" not in _text_flags("nunca roto, impecable")

    def test_texto_limpo_nao_gera_flag_de_defeito(self):
        flags = _text_flags("iphone 14 pro max 256gb impecable con factura")
        assert not [f for f in flags if f != "precintado_o_garantia"]

    def test_sinal_citado_duas_vezes_conta_uma(self):
        assert _text_flags("pantalla rota, cristal frontal rajado").count("pantalla_rota") == 1


class TestAjustesComerciais:
    """Defects lower the target price; points are only for bonuses."""

    @pytest.mark.parametrize(
        "flag,custo",
        [
            ("face_id_inoperante", 120),
            ("pantalla_cambiada", 80),
            ("pantalla_rota", 120),
            ("camara_o_audio", 80),
            ("trasera_rota", 50),
            ("bateria_cambiada", 40),
        ],
    )
    def test_custo_de_cada_flag(self, flag, custo):
        assert IPHONE.reference_discount_eur({"flags": [flag]}) == custo

    def test_so_a_garantia_ou_lacre_pontua(self):
        assert _PESOS == {"precintado_o_garantia": 3}

    def test_trasera_doi_menos_que_a_frente(self):
        frente = IPHONE.reference_discount_eur({"flags": ["pantalla_rota"]})
        tras = IPHONE.reference_discount_eur({"flags": ["trasera_rota"]})
        assert tras < frente

    def test_desconto_de_pecas_diferentes_soma(self):
        assert (
            IPHONE.reference_discount_eur({"flags": ["pantalla_cambiada", "trasera_rota"]}) == 130
        )

    def test_duas_flags_da_tela_cobram_so_o_maior_custo(self):
        assert (
            IPHONE.reference_discount_eur({"flags": ["pantalla_cambiada", "pantalla_rota"]}) == 120
        )

    def test_flag_grave_nao_tem_custo(self):
        assert IPHONE.reference_discount_eur({"flags": ["icloud_bloqueado"]}) == 0
        assert IPHONE.reference_discount_eur({"flags": ["imei_bloqueado"]}) == 0

    @pytest.mark.parametrize(
        "saude,custo",
        [(72, 80), (79, 80), (80, 0), (88, 0), (94, 0), (95, 0), (100, 0)],
    )
    def test_saude_da_bateria_reduz_referencia(self, saude, custo):
        assert IPHONE.reference_discount_eur({"battery_health_pct": saude}) == custo

    @pytest.mark.parametrize("saude,bonus", [(79, 0), (94, 0), (95, 3), (100, 3)])
    def test_so_bateria_muito_saudavel_da_bonus(self, saude, bonus):
        assert IPHONE.score_penalty({"battery_health_pct": saude}) == bonus

    def test_saude_ausente_e_neutra(self):
        # Most listings do not mention it; penalizing silence would be a
        # systematic discount.
        assert IPHONE.score_penalty({}) == 0
        assert IPHONE.score_penalty({"battery_health_pct": None}) == 0
        assert IPHONE.score_penalty({"battery_health_pct": "no informada"}) == 0
        assert IPHONE.reference_discount_eur({}) == 0

    def test_flag_desconhecida_nao_quebra(self):
        assert IPHONE.score_penalty({"flags": ["cosa_que_no_existe"]}) == 0
