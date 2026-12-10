"""Tests for the generic profile (`app/products/generico.py`).

It is the default profile (`default_profile_key()`). Key assembly is covered in
`tests/test_motor.py`; here we test this profile's Spanish vocabulary and its
`ProductProfile` wiring.
"""

import subprocess
import sys
from pathlib import Path

import pytest

from app.products.base import default_profile_key, get_profile
from app.products.generico import (
    _ACOMPANHA,
    _GRAVE_RX,
    _IMPACTO,
    _MOTOR,
    _PESOS,
    _RUIDO,
    _SINAIS,
    _SINONIMOS,
    PROFILE,
    _score_penalty,
    _text_flags,
)

RAIZ = Path(__file__).resolve().parents[1]


def chaves(marca=None, modelo=None, variante=None, **extra):
    """Profile keys, through the same path production uses (`PROFILE`)."""
    data = {"marca": marca, "modelo": modelo, "variante": variante, **extra}
    return PROFILE.build_keys({k: v for k, v in data.items() if v is not None})


class TestRegistro:
    def test_o_generico_e_o_perfil_padrao(self):
        assert default_profile_key() == "generico"
        assert get_profile("generico") is PROFILE

    def test_chave_desconhecida_cai_no_generico(self):
        # Erased sensor listing, null key, misspelled key: none may end up
        # without a profile, since without one there is no prompt, key or score.
        assert get_profile("nao_existe") is PROFILE
        assert get_profile(None) is PROFILE
        assert get_profile("") is PROFILE

    def test_importar_o_pacote_basta_para_registrar(self):
        # `register` runs when the profile module is imported, and
        # `app/products/__init__.py` triggers that import. Without it,
        # `get_profile` would raise KeyError for every consumer.
        codigo = "import app.products as p; print(p.get_profile('nao_existe').key)"
        r = subprocess.run([sys.executable, "-c", codigo], cwd=RAIZ, capture_output=True, text=True)
        assert r.returncode == 0, r.stderr
        assert r.stdout.strip() == "generico"

    def test_identidade_do_perfil(self):
        assert PROFILE.key == "generico"
        assert PROFILE.display_name == "Produtos (geral)"
        # The plural is declared: appending "s" would give "Produtos (geral)s".
        assert PROFILE.display_name_plural == "Produtos em geral"
        assert PROFILE.noun == "produto"
        assert PROFILE.example_url.startswith("https://es.wallapop.com/")

    def test_piso_de_preco_do_generico(self):
        # 10 EUR. The default (100) was tuned for Apple products and would leave
        # `ref_count` stuck at 0 for cheap items like headphones or tools.
        assert PROFILE.ref_price_floor_eur == 10

    def test_afirma_chaves_conhecidas(self):
        # Without a closed catalog the key uses what the AI read, and the AI
        # changes spelling every batch. This prevents silent fragmentation.
        assert PROFILE.afirma_chaves_conhecidas is True

    def test_a_fiacao_aponta_para_o_motor(self):
        assert PROFILE.build_keys == _MOTOR.build_keys
        assert PROFILE.label == _MOTOR.label
        assert PROFILE.corroborate == _MOTOR.corroborate
        assert PROFILE.text_flags is _text_flags
        assert PROFILE.score_penalty is _score_penalty
        assert PROFILE.grave_defect_rx is _GRAVE_RX

    def test_specs_do_wallapop(self):
        # Wallapop detail `type_attributes`, present in every category.
        assert PROFILE.spec_props == (
            "brand",
            "model",
            "storage_capacity",
            "color",
            "condition",
        )

    def test_campos_extras_do_schema(self):
        assert set(PROFILE.extra_fields) == {
            "marca",
            "modelo",
            "variante",
            "impacto_funcional",
        }
        assert PROFILE.extra_fields["impacto_funcional"]["enum"] == [
            "nenhum",
            "estetico",
            "limita_uso",
            "nao_funciona",
        ]

    def test_sem_regua_de_escopo_por_titulo(self):
        # Accessories are not dropped by title here: no title starts `skipped`.
        assert PROFILE.out_of_scope("funda de silicona para iphone 15") is False
        assert PROFILE.out_of_scope("") is False


class TestPromptEmEspanhol:
    def test_avisa_que_o_anuncio_esta_em_espanhol(self):
        assert "ESPANHOL" in PROFILE.prompt_rules

    def test_a_geracao_pertence_ao_modelo(self):
        # The costliest mistake: a generation inside `variante` would merge
        # iPad Air 4 and iPad Air 5 in the coarse key.
        assert "GERACAO pertence ao `modelo`" in PROFILE.prompt_rules

    @pytest.mark.parametrize(
        "red_flag",
        ["no enciende", "para piezas", "solo caja", "replica", "solo cambio"],
    )
    def test_pede_as_red_flags_em_espanhol(self, red_flag):
        assert red_flag in PROFILE.prompt_rules

    def test_o_prompt_e_a_tabela_de_impacto_falam_o_mesmo(self):
        # If they diverge, the AI returns a value the score ignores and the
        # discount silently disappears.
        assert set(PROFILE.extra_fields["impacto_funcional"]["enum"]) == set(_IMPACTO)
        for valor in _IMPACTO:
            assert valor in PROFILE.prompt_rules


class TestVocabulario:
    def test_con_e_sin_nao_sao_ruido(self):
        # They separate "1tb con lector" from "1tb sin lector": PS5 vs PS5
        # Digital, two prices.
        assert "con" not in _RUIDO
        assert "sin" not in _RUIDO

    def test_caja_e_acompanhamento_e_nao_ruido(self):
        # As noise it would be erased everywhere and break the key of a "caja de
        # herramientas", which is a product.
        assert "caja" in _ACOMPANHA
        assert "caja" not in _RUIDO

    def test_lector_nao_e_acompanhamento(self):
        assert "lector" not in _ACOMPANHA
        assert "lector" not in _RUIDO

    def test_todo_sinal_tem_peso(self):
        # A flag without weight is a discount that never applies, silently.
        for nome, _rx, _guarda in _SINAIS:
            assert nome in _PESOS


class TestCanonizacao:
    def test_ruido_de_estado_e_de_venda_nao_entra_na_chave(self):
        fina, grossa, _ = chaves(
            marca="Apple",
            modelo="iPhone 15 precintado",
            variante="128 GB oferta urge",
        )
        assert grossa == "gen_apple_iphone_15"
        assert fina == "gen_apple_iphone_15_128gb"
        for palavra in ("precintado", "oferta", "urge"):
            assert palavra not in fina

    def test_a_mesma_coisa_escrita_de_dois_jeitos_converge(self):
        # Fragmentation: two spellings, two keys with 3 listings each, neither
        # reaches the minimum of 5 and both stay silent.
        assert chaves(marca="Apple", modelo="iPad Air 5", variante="256gb nuevo") == chaves(
            marca="Apple",
            modelo="iPad Air 5",
            variante="256 GB seminuevo, envio incluido",
        )

    @pytest.mark.parametrize(
        ("texto", "esperado"),
        [
            ("5a generacion", "5"),
            ("5ª generación", "5"),
            ("generacion 5", "5"),
            ("5 gen", "5"),
            ("gen 5", "5"),
            ("1 TB", "1024gb"),
            ("1tb", "1024gb"),
            ("256 GB", "256gb"),
            ("45 mm", "45mm"),
            ("65 pulgadas", "65pulgadas"),
            ("65 pulgada", "65pulgadas"),
        ],
    )
    def test_regras_de_geracao_e_de_medida(self, texto, esperado):
        assert _MOTOR.canon(texto) == esperado

    def test_o_tb_e_o_gb_sao_o_mesmo_degrau_de_preco(self):
        assert _MOTOR.canon("1tb") == _MOTOR.canon("1024 gb")

    @pytest.mark.parametrize(
        "grafia",
        ["ps5", "PS 5", "play 5", "playstation5", "PlayStation 5"],
    )
    def test_sinonimos_do_playstation(self, grafia):
        assert _MOTOR.canon(grafia) == "playstation_5"

    @pytest.mark.parametrize(
        "grafia",
        [
            "gafas rayban meta",
            "gafas ray-ban meta",
            "gafas meta",
            "Gafas Ray Ban Meta",
            # Both word orders appear in Spanish listings; the full-phrase entry
            # keeps the second from becoming "ray_ban_meta_ray_ban" (the tail
            # "gafas_meta" alone does not consume).
            "gafas meta ray-ban",
            "Gafas Meta Ray Ban",
        ],
    )
    def test_a_cadeia_de_sinonimos_chega_no_ray_ban_meta(self, grafia):
        assert _MOTOR.canon(grafia) == "ray_ban_meta"

    @pytest.mark.parametrize(
        "grafia",
        ["iwatch", "reloj apple", "reloj apple watch", "watch apple"],
    )
    def test_sinonimo_de_varios_tokens_nao_duplica_a_cauda(self, grafia):
        # List rule: a multi-token key that is a prefix of a real phrase needs
        # the full-phrase entry, or the tail is left over ("apple_watch_watch").
        assert _MOTOR.canon(grafia) == "apple_watch"

    def test_portatil_converge_com_e_sem_a_cauda(self):
        assert _MOTOR.canon("portatil") == "laptop"
        assert _MOTOR.canon("ordenador portatil") == "laptop"

    @pytest.mark.parametrize(
        ("grafia", "esperado"),
        [
            ("movil", "smartphone"),
            ("telefono", "smartphone"),
            ("television", "tv"),
            ("televisor", "tv"),
            ("smart tv", "tv"),
            ("wi-fi", "wifi"),
            ("rayban", "ray_ban"),
            ("ps4", "playstation_4"),
        ],
    )
    def test_demais_sinonimos(self, grafia, esperado):
        assert _MOTOR.canon(grafia) == esperado

    def test_nenhuma_entrada_sozinha_gera_token_repetido(self):
        # Shallow check only: canonicalizes each key alone and catches
        # self-destructive entries ("x_y" -> "y_y"). It cannot see the tail trap,
        # which only shows when the short key meets the long phrase (next test).
        for chave in _SINONIMOS:
            tokens = _MOTOR.canon(chave.replace("_", " ")).split("_")
            assert len(tokens) == len(set(tokens)), chave

    def test_nenhuma_chave_curta_deixa_cauda_na_frase_longa(self):
        # The real check of the list rule: for each key that prefixes another,
        # canonicalizing the long phrase must not leave a repeated piece.
        #
        # It checks any repeated token, not only adjacent ones, because the tail
        # comes back split when the value has several tokens:
        # "ray_ban_meta_ray_ban" has no equal neighbours.
        pares = [
            (curta, longa)
            for curta in _SINONIMOS
            for longa in _SINONIMOS
            if longa.startswith(curta + "_")
        ]
        # Guard against the check above going vacuous if someone removes the
        # full-phrase entries. Current pairs: gafas_meta/gafas_meta_ray_ban and
        # reloj_apple/reloj_apple_watch.
        assert len(pares) >= 2, pares
        for curta, longa in pares:
            tokens = _MOTOR.canon(longa.replace("_", " ")).split("_")
            assert len(tokens) == len(set(tokens)), (curta, longa, tokens)


class TestChavesDoPerfil:
    def test_ipad_air_5_com_geracao_por_extenso(self):
        fina, grossa, assumidas = chaves(
            marca="Apple",
            modelo="iPad Air 5ª generación",
            variante="256 GB WiFi nuevo",
        )
        assert grossa == "gen_apple_ipad_air_5"
        assert fina == "gen_apple_ipad_air_5_256gb_wifi"
        assert assumidas == []

    def test_a_geracao_separa_produtos_de_precos_diferentes(self):
        _, g4, _ = chaves(marca="Apple", modelo="iPad Air 4a generacion")
        _, g5, _ = chaves(marca="Apple", modelo="iPad Air 5a generacion")
        assert g4 == "gen_apple_ipad_air_4"
        assert g5 == "gen_apple_ipad_air_5"

    def test_o_ps5_digital_nao_cai_na_chave_do_ps5_con_lector(self):
        # The console with a disc reader costs more; merging them would drag
        # the median down and the alert would never come.
        con, grossa_con, _ = chaves(marca="Sony", modelo="PS5", variante="1TB con lector")
        sin, grossa_sin, _ = chaves(marca="Sony", modelo="PS5", variante="1TB sin lector")
        assert grossa_con == grossa_sin == "gen_sony_playstation_5"
        assert con == "gen_sony_playstation_5_1024gb_con_lector"
        assert sin == "gen_sony_playstation_5_1024gb_lector_sin"
        assert con != sin

    def test_gafas_ray_ban_meta_com_o_que_acompanha(self):
        fina, grossa, _ = chaves(modelo="gafas rayban meta", variante="con caja y factura")
        assert grossa == "gen_ray_ban_meta"
        # A listing with the box costs more; a separate "con caja" ruler would
        # be inflated and never flag an opportunity.
        assert fina is None

    def test_a_configuracao_sobrevive_ao_que_acompanha(self):
        fina, _, _ = chaves(
            marca="Apple",
            modelo="Apple Watch Series 10",
            variante="46mm gps con caja y factura",
        )
        assert fina == "gen_apple_apple_watch_series_10_46mm_gps"

    def test_caja_continua_identificando_produto_no_modelo(self):
        # The guard applies only to the variant: in the model, "caja de
        # herramientas" is the product itself.
        _, grossa, _ = chaves(marca="Stanley", modelo="Caja de herramientas")
        assert grossa == "gen_stanley_caja_herramientas"

    def test_todos_los_accesorios_nao_vira_configuracao(self):
        fina, _, _ = chaves(
            marca="Sony", modelo="PlayStation 5", variante="con todos los accesorios"
        )
        assert fina is None

    def test_label_legivel(self):
        assert PROFILE.label("gen_apple_ipad_air_5_256gb_wifi") == ("apple ipad air 5 256gb wifi")
        assert PROFILE.label(None) == "sem chave"


class TestCorroboracao:
    def test_variante_com_eco_no_texto_do_vendedor_passa(self):
        eff, ev = PROFILE.corroborate(
            {"marca": "Apple", "modelo": "iPad Air 5", "variante": "256GB WiFi"},
            "vendo ipad air 5 de 256 gb wifi, impecable",
            "",
        )
        assert ev["variante"] == "text"
        assert "_variante_parcial" not in eff

    def test_variante_inventada_derruba_a_chave_fina(self):
        # The AI asserts variants out of nothing. Without the guard, the ghost
        # key never gathers comparables and never alerts.
        eff, ev = PROFILE.corroborate(
            {"marca": "Apple", "modelo": "iPad Air 5", "variante": "1TB WiFi"},
            "vendo ipad air 5 en buen estado, precintado",
            "",
        )
        fina, grossa, assumidas = PROFILE.build_keys(
            {**eff, "marca": "Apple", "modelo": "iPad Air 5"}
        )
        assert ev["variante"] == "none"
        assert ev["confidence_cap"] == 0.5
        assert fina is None
        assert grossa == "gen_apple_ipad_air_5"
        assert assumidas == ["variante"]

    def test_o_atributo_estruturado_do_wallapop_nao_serve_de_eco(self):
        _, ev = PROFILE.corroborate(
            {"variante": "256gb"}, "vendo ipad air", "storage_capacity 256 gb"
        )
        assert ev["variante"] == "none"


class TestDefeitoGrave:
    @pytest.mark.parametrize(
        "texto",
        [
            "no enciende",
            "no arranca",
            "no funciona nada",
            "no da imagen",
            "se vende para piezas",
            "solo piezas",
            "despiece",
            "el movil se ha mojado",
            "conector oxidado",
            "daño por agua",
            "dano por agua",
            "placa quemada",
            "placa estropeada",
            "es una réplica",
            "es una replica",
            "clon del original",
            "copia exacta",
            "calidad 1:1",
            "solo caja",
            "solo la caja del iphone 15",
            "solo cambio, no vendo",
            "permuto solo por un movil",
        ],
    )
    def test_casos_graves_do_catalogo(self, texto):
        assert _GRAVE_RX.search(texto) is not None

    @pytest.mark.parametrize(
        "texto",
        [
            "enciende y funciona todo perfectamente",
            "precintado, con caja y factura",
            "envio incluido, entrega en mano",
            "bateria en buen estado, poco uso",
            "iphone 15 de 128 gb, color negro",
            "se vende con todos los accesorios",
        ],
    )
    def test_texto_inocuo_nao_e_grave(self, texto):
        assert _GRAVE_RX.search(texto) is None

    def test_vender_so_a_caixa_e_o_golpe_classico(self):
        # The listing shows the product photo and price, but what is for sale is
        # the box.
        assert _GRAVE_RX.search("vendo solo la caja, sin el movil") is not None


class TestSinaisDeTexto:
    @pytest.mark.parametrize(
        ("texto", "flag"),
        [
            ("la pantalla rota", "pantalla_rota"),
            ("cristal rajado", "pantalla_rota"),
            ("tiene una grieta en el marco", "pantalla_rota"),
            ("bateria degradada", "bateria_degradada"),
            ("batería agotada", "bateria_degradada"),
            ("bateria para cambiar", "bateria_degradada"),
            ("salud de bateria al 72%", "bateria_degradada"),
            ("el puerto usb no funciona", "no_funciona_algo"),
            ("dejó de funcionar hace un mes", "no_funciona_algo"),
            ("falla el boton lateral", "no_funciona_algo"),
            ("se vende sin cargador", "sin_cargador"),
            ("no incluye cargador", "sin_cargador"),
            ("precintado, sin abrir", "precintado_o_garantia"),
            ("con factura de la tienda", "precintado_o_garantia"),
        ],
    )
    def test_sinais_do_catalogo(self, texto, flag):
        assert flag in _text_flags(texto)

    @pytest.mark.parametrize(
        "texto",
        [
            "pantalla impecable, sin marcas",
            "todo funciona correctamente",
            "salud de bateria al 89%",
            "con cargador original",
        ],
    )
    def test_texto_inocuo_nao_levanta_sinal(self, texto):
        assert _text_flags(texto) == []

    def test_a_negacao_logo_antes_inverte_o_sinal(self):
        # "nunca tuvo la pantalla rota" is a selling point; reading it as a
        # defect would reject the good listing.
        assert _text_flags("nunca tuvo la pantalla rota") == []
        assert _text_flags("sin grieta ninguna") == []
        # Same on the good side: "sin garantia" cannot become a plus.
        assert _text_flags("se vende sin garantia") == []

    def test_a_negacao_so_vale_perto_do_sinal(self):
        # Without the window, a negation at the start would erase a defect
        # declared three lines later.
        flags = _text_flags("sin cargador. el altavoz izquierdo derecho no funciona")
        assert "no_funciona_algo" in flags

    def test_o_defeito_que_e_a_propria_negacao_nao_leva_guarda(self):
        # "sin cargador" means it is not included; applying the guard would
        # erase the very signal we want.
        assert _text_flags("se vende sin cargador") == ["sin_cargador"]

    def test_varios_sinais_de_uma_vez_em_ordem_estavel(self):
        assert _text_flags("pantalla rota y la bateria degradada") == [
            "pantalla_rota",
            "bateria_degradada",
        ]

    def test_texto_vazio_ou_nulo(self):
        assert _text_flags("") == []
        assert _text_flags(None) == []

    def test_o_sinal_e_procurado_em_maiuscula_tambem(self):
        assert "pantalla_rota" in _text_flags("PANTALLA ROTA, se vende como esta")


class TestPontuacao:
    def test_os_pesos_do_catalogo(self):
        assert _score_penalty({"flags": ["pantalla_rota"]}) == -10
        assert _score_penalty({"flags": ["bateria_degradada"]}) == -8
        assert _score_penalty({"flags": ["no_funciona_algo"]}) == -8
        assert _score_penalty({"flags": ["sin_cargador"]}) == -2
        assert _score_penalty({"flags": ["precintado_o_garantia"]}) == 3

    def test_os_sinais_somam(self):
        assert _score_penalty({"flags": ["pantalla_rota", "sin_cargador"]}) == -12

    @pytest.mark.parametrize(
        ("impacto", "pontos"),
        [("nenhum", 0), ("estetico", -4), ("limita_uso", -12), ("nao_funciona", -30)],
    )
    def test_o_impacto_funcional_pesa(self, impacto, pontos):
        # The AI cannot price spare parts per category. What it answers well is
        # whether the product works, works with limits, or does not work.
        assert _score_penalty({"impacto_funcional": impacto}) == pontos

    def test_sinal_e_impacto_se_somam(self):
        assert (
            _score_penalty({"flags": ["pantalla_rota"], "impacto_funcional": "limita_uso"}) == -22
        )

    def test_payload_vazio_nao_desconta(self):
        assert _score_penalty({}) == 0.0
        assert _score_penalty({"flags": None, "impacto_funcional": None}) == 0.0

    def test_valor_desconhecido_e_ignorado(self):
        # The payload comes from the LLM: an out-of-enum value must not crash or
        # discount by accident.
        assert _score_penalty({"flags": ["marciano"]}) == 0.0
        assert _score_penalty({"impacto_funcional": "catastrofico"}) == 0.0
