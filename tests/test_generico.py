"""Testes do perfil generico (`app/products/generico.py`).

O generico e o perfil PADRAO (`default_profile_key()`) e o primeiro consumidor
real da espinha da T1.4 mais o canon/motor da T1.5. O que se exercita aqui NAO e
o mecanismo de montar chave (isso e `tests/test_motor.py`), e sim o VOCABULARIO
espanhol deste perfil e a fiacao dele no `ProductProfile`.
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
    """As chaves do perfil, pelo caminho que a producao usa (`PROFILE`)."""
    data = {"marca": marca, "modelo": modelo, "variante": variante, **extra}
    return PROFILE.build_keys({k: v for k, v in data.items() if v is not None})


class TestRegistro:
    def test_o_generico_e_o_perfil_padrao(self):
        assert default_profile_key() == "generico"
        assert get_profile("generico") is PROFILE

    def test_chave_desconhecida_cai_no_generico(self):
        # Anuncio de sensor apagado, chave nula, chave escrita errado: nenhum
        # deles pode ficar sem perfil, porque sem perfil nao ha prompt nem
        # chave nem score.
        assert get_profile("nao_existe") is PROFILE
        assert get_profile(None) is PROFILE
        assert get_profile("") is PROFILE

    def test_importar_o_pacote_basta_para_registrar(self):
        # O `register` roda no import do modulo do perfil, e quem dispara esse
        # import e o `app/products/__init__.py`. Sem essa linha o perfil padrao
        # so existiria para quem importasse `app.products.generico` na mao, e o
        # `get_profile` de qualquer consumidor levantaria KeyError.
        codigo = "import app.products as p; print(p.get_profile('nao_existe').key)"
        r = subprocess.run(
            [sys.executable, "-c", codigo], cwd=RAIZ, capture_output=True, text=True
        )
        assert r.returncode == 0, r.stderr
        assert r.stdout.strip() == "generico"

    def test_identidade_do_perfil(self):
        assert PROFILE.key == "generico"
        assert PROFILE.display_name == "Produtos (geral)"
        # O plural e DECLARADO: colar um "s" produziria "Produtos (geral)s".
        assert PROFILE.display_name_plural == "Produtos em geral"
        assert PROFILE.noun == "produto"
        assert PROFILE.example_url.startswith("https://es.wallapop.com/")

    def test_piso_de_preco_do_generico(self):
        # Decisao 3 da spec: 10 EUR. O padrao (100) foi calibrado com produto
        # Apple e viraria armadilha num perfil que tambem cobre fone e
        # ferramenta: `ref_count` ficaria preso em 0 para sempre, em silencio.
        assert PROFILE.ref_price_floor_eur == 10

    def test_afirma_chaves_conhecidas(self):
        # Perfil SEM catalogo fechado monta a chave com o que a IA leu, e a IA
        # reinventa a grafia a cada lote. Sem isto, fragmentacao silenciosa.
        assert PROFILE.afirma_chaves_conhecidas is True

    def test_a_fiacao_aponta_para_o_motor(self):
        assert PROFILE.build_keys == _MOTOR.build_keys
        assert PROFILE.label == _MOTOR.label
        assert PROFILE.corroborate == _MOTOR.corroborate
        assert PROFILE.text_flags is _text_flags
        assert PROFILE.score_penalty is _score_penalty
        assert PROFILE.grave_defect_rx is _GRAVE_RX

    def test_specs_do_wallapop(self):
        # `type_attributes` do detalhe do Wallapop, que existem em toda
        # categoria (ao contrario da OLX, que nao tem conjunto comum).
        assert PROFILE.spec_props == (
            "brand", "model", "storage_capacity", "color", "condition",
        )

    def test_campos_extras_do_schema(self):
        assert set(PROFILE.extra_fields) == {
            "marca", "modelo", "variante", "impacto_funcional",
        }
        assert PROFILE.extra_fields["impacto_funcional"]["enum"] == [
            "nenhum", "estetico", "limita_uso", "nao_funciona",
        ]

    def test_sem_regua_de_escopo_por_titulo(self):
        # O generico da OLX descarta acessorio pelo titulo; aqui nao, de
        # proposito (ver o relatorio da tarefa). Nenhum titulo nasce `skipped`.
        assert PROFILE.out_of_scope("funda de silicona para iphone 15") is False
        assert PROFILE.out_of_scope("") is False


class TestPromptEmEspanhol:
    def test_avisa_que_o_anuncio_esta_em_espanhol(self):
        assert "ESPANHOL" in PROFILE.prompt_rules

    def test_a_geracao_pertence_ao_modelo(self):
        # O erro mais caro do perfil: geracao dentro da `variante` faz a chave
        # grossa juntar iPad Air 4 com iPad Air 5.
        assert "GERACAO pertence ao `modelo`" in PROFILE.prompt_rules

    @pytest.mark.parametrize(
        "red_flag",
        ["no enciende", "para piezas", "solo caja", "replica", "solo cambio"],
    )
    def test_pede_as_red_flags_em_espanhol(self, red_flag):
        assert red_flag in PROFILE.prompt_rules

    def test_o_prompt_e_a_tabela_de_impacto_falam_o_mesmo(self):
        # Se as duas divergirem, a IA devolve um valor que o score ignora e o
        # desconto some sem erro nenhum.
        assert set(PROFILE.extra_fields["impacto_funcional"]["enum"]) == set(_IMPACTO)
        for valor in _IMPACTO:
            assert valor in PROFILE.prompt_rules


class TestVocabulario:
    def test_con_e_sin_nao_sao_ruido(self):
        # Sao a diferenca entre "1tb con lector" e "1tb sin lector", que e PS5
        # normal contra PS5 Digital, dois precos distintos.
        assert "con" not in _RUIDO
        assert "sin" not in _RUIDO

    def test_caja_e_acompanhamento_e_nao_ruido(self):
        # No ruido ela seria apagada em toda parte e destruiria a chave de uma
        # "caja de herramientas", que e produto.
        assert "caja" in _ACOMPANHA
        assert "caja" not in _RUIDO

    def test_lector_nao_e_acompanhamento(self):
        assert "lector" not in _ACOMPANHA
        assert "lector" not in _RUIDO

    def test_todo_sinal_tem_peso(self):
        # Flag sem peso e desconto que nunca acontece, sem erro e sem log.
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
        # Fragmentacao: duas grafias, duas chaves, cada uma com 3 anuncios,
        # nenhuma chega aos 5 minimos e as duas ficam mudas para sempre.
        assert (
            chaves(marca="Apple", modelo="iPad Air 5", variante="256gb nuevo")
            == chaves(
                marca="Apple",
                modelo="iPad Air 5",
                variante="256 GB seminuevo, envio incluido",
            )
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
            # As duas ordens do nome comercial existem no anuncio espanhol, e a
            # entrada da frase INTEIRA e o que impede a segunda de virar
            # "ray_ban_meta_ray_ban" (a cauda que "gafas_meta", sozinha, nao
            # consome). Sem ela o mesmo produto nascia em duas chaves.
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
        # Regra de manutencao da lista: chave de varios tokens que e PREFIXO de
        # uma frase real precisa da entrada da frase inteira, senao a cauda
        # sobra ("apple_watch_watch") e fragmenta em vez de convergir.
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
        # Varredura RASA, e so isso: canoniza cada chave ISOLADA e cobre a
        # entrada que se autodestroi (a que produz token repetido sozinha, tipo
        # "x_y" -> "y_y"). Ela NAO ve a armadilha da cauda, porque a cauda so
        # aparece quando a chave curta encontra a frase LONGA, que esta na
        # varredura de baixo. Antes da correcao das gafas esta aqui passava com
        # o defeito vivo, entao ela nao serve de rede sozinha.
        for chave in _SINONIMOS:
            tokens = _MOTOR.canon(chave.replace("_", " ")).split("_")
            assert len(tokens) == len(set(tokens)), chave

    def test_nenhuma_chave_curta_deixa_cauda_na_frase_longa(self):
        # Varredura de VERDADE da regra de manutencao da lista: para cada chave
        # que e PREFIXO de outra, canonizar a frase LONGA nao pode deixar
        # pedaco repetido. E o que a chave curta nao consome que sobra
        # ("apple_watch" + "watch" -> "apple_watch_watch").
        #
        # A checagem e por token REPETIDO, e nao por token repetido ADJACENTE,
        # porque a cauda volta separada quando o valor tem varios tokens:
        # "gafas meta ray ban" quebrado devolvia "ray_ban_meta_ray_ban", onde
        # nenhum vizinho e igual ao outro e so a contagem denuncia.
        pares = [
            (curta, longa)
            for curta in _SINONIMOS
            for longa in _SINONIMOS
            if longa.startswith(curta + "_")
        ]
        # A varredura fica vazia (e verde a toa) se alguem apagar as entradas de
        # frase inteira em vez de acrescenta-las, que e exatamente o defeito que
        # ela persegue. Os pares de hoje sao gafas_meta/gafas_meta_ray_ban e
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
        # O console con lector custa bem mais. Juntar os dois poe o barato na
        # mediana do caro: alerta que nunca vem, e mediana puxada para baixo.
        con, grossa_con, _ = chaves(marca="Sony", modelo="PS5", variante="1TB con lector")
        sin, grossa_sin, _ = chaves(marca="Sony", modelo="PS5", variante="1TB sin lector")
        assert grossa_con == grossa_sin == "gen_sony_playstation_5"
        assert con == "gen_sony_playstation_5_1024gb_con_lector"
        assert sin == "gen_sony_playstation_5_1024gb_lector_sin"
        assert con != sin

    def test_gafas_ray_ban_meta_com_o_que_acompanha(self):
        fina, grossa, _ = chaves(
            modelo="gafas rayban meta", variante="con caja y factura"
        )
        assert grossa == "gen_ray_ban_meta"
        # Anuncio com caja custa mais caro: uma regua propria de "con caja"
        # nasceria inflada e o produto nunca mais acusaria oportunidade.
        assert fina is None

    def test_a_configuracao_sobrevive_ao_que_acompanha(self):
        fina, _, _ = chaves(
            marca="Apple",
            modelo="Apple Watch Series 10",
            variante="46mm gps con caja y factura",
        )
        assert fina == "gen_apple_apple_watch_series_10_46mm_gps"

    def test_caja_continua_identificando_produto_no_modelo(self):
        # A trava vale so na variante: no MODELO, "caja de herramientas" e o
        # produto, e apagar "caja" ali destruiria a chave dele.
        _, grossa, _ = chaves(marca="Stanley", modelo="Caja de herramientas")
        assert grossa == "gen_stanley_caja_herramientas"

    def test_todos_los_accesorios_nao_vira_configuracao(self):
        fina, _, _ = chaves(
            marca="Sony", modelo="PlayStation 5", variante="con todos los accesorios"
        )
        assert fina is None

    def test_label_legivel(self):
        assert PROFILE.label("gen_apple_ipad_air_5_256gb_wifi") == (
            "apple ipad air 5 256gb wifi"
        )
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
        # A IA afirma variante a partir de nada, com conviccao. Sem a trava, a
        # chave fantasma nunca junta comparaveis e nunca alerta, em silencio.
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
        # O anuncio traz a foto do produto e o preco de um produto, e o que
        # esta a venda e a EMBALAGEM.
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
        # "nunca tuvo la pantalla rota" e argumento de VENDA, e le-lo como
        # defeito derrubaria justamente o anuncio bom.
        assert _text_flags("nunca tuvo la pantalla rota") == []
        assert _text_flags("sin grieta ninguna") == []
        # E o mesmo do lado bom: "sin garantia" nao pode virar ponto positivo.
        assert _text_flags("se vende sin garantia") == []

    def test_a_negacao_so_vale_perto_do_sinal(self):
        # Sem a janela, uma negacao no comeco do anuncio apagaria um defeito
        # declarado tres linhas depois.
        flags = _text_flags(
            "sin cargador. el altavoz izquierdo derecho no funciona"
        )
        assert "no_funciona_algo" in flags

    def test_o_defeito_que_e_a_propria_negacao_nao_leva_guarda(self):
        # "sin cargador" quer dizer que ele NAO vem; aplicar a guarda ali
        # apagaria exatamente o sinal que se quer pegar.
        assert _text_flags("se vende sin cargador") == ["sin_cargador"]

    def test_varios_sinais_de_uma_vez_em_ordem_estavel(self):
        assert _text_flags("pantalla rota y la bateria degradada") == [
            "pantalla_rota", "bateria_degradada",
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
        # Perguntar a IA "quao prejudicial e isto" exigiria que ela soubesse
        # preco de peca por categoria, e ela chutaria. A pergunta que ela
        # responde bem e se o produto funciona, funciona com limitacao, ou nao.
        assert _score_penalty({"impacto_funcional": impacto}) == pontos

    def test_sinal_e_impacto_se_somam(self):
        assert _score_penalty(
            {"flags": ["pantalla_rota"], "impacto_funcional": "limita_uso"}
        ) == -22

    def test_payload_vazio_nao_desconta(self):
        assert _score_penalty({}) == 0.0
        assert _score_penalty({"flags": None, "impacto_funcional": None}) == 0.0

    def test_valor_desconhecido_e_ignorado(self):
        # O payload vem do LLM: valor fora do enum nao pode explodir nem
        # descontar por acidente.
        assert _score_penalty({"flags": ["marciano"]}) == 0.0
        assert _score_penalty({"impacto_funcional": "catastrofico"}) == 0.0
