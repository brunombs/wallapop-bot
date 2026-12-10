"""Testes do mecanismo de canonizacao (`app/products/canon.py`).

O vocabulario aqui e de TESTE, em espanhol, e nao pertence a perfil nenhum: os
seis perfis chegam nas tarefas seguintes e cada um traz o seu. O que este
arquivo exercita e o MECANISMO, principalmente as duas COLISOES que custaram
achado critico na OLX e que `cortar_com_prioridade` existe para evitar.
"""

import re

import pytest

from app.products.canon import (
    Vocabulario,
    bruto,
    compilar_sinonimos,
    cortar_cauda,
    cortar_com_prioridade,
    tem_eco,
)

# Palavras que descrevem o ESTADO ou a VENDA, nao o produto. "con" e "sin"
# NUNCA entram aqui: sao a diferenca entre "1tb con lector" e "1tb sin lector",
# que e PS5 normal contra PS5 Digital, dois precos distintos.
_RUIDO = frozenset(
    {
        "nuevo",
        "nueva",
        "usado",
        "usada",
        "seminuevo",
        "precintado",
        "original",
        "impecable",
        "urgente",
        "barato",
        "acepto",
        "tarjeta",
        "envio",
        "modelo",
        "version",
        "generacion",
        "de",
        "del",
        "la",
        "el",
        "los",
        "las",
        "y",
    }
)

_SINONIMOS: dict[str, str] = {
    "ps5": "playstation_5",
    "ps_5": "playstation_5",
    "play_5": "playstation_5",
    "playstation5": "playstation_5",
    "rayban": "ray_ban",
    "gafas_meta": "ray_ban_meta",
    "gafas_meta_ray_ban": "ray_ban_meta",
    "gafas_ray_ban_meta": "ray_ban_meta",
    "smart_tv": "tv",
    "television": "tv",
    "televisor": "tv",
    "wi_fi": "wifi",
    "movil": "smartphone",
}

_REGRAS: tuple[tuple["re.Pattern[str]", object], ...] = (
    (re.compile(r"(?<![a-z0-9])(\d{1,2})_?a?_generacion(?![a-z0-9])"), r"\1"),
    (re.compile(r"(?<![a-z0-9])generacion_(\d{1,2})(?![a-z0-9])"), r"\1"),
    (
        re.compile(r"(?<![a-z0-9])(\d{1,2})_?tb(?![a-z0-9])"),
        lambda m: f"{int(m.group(1)) * 1024}gb",
    ),
    (re.compile(r"(?<![a-z0-9])(\d{1,5})_?gb(?![a-z0-9])"), r"\1gb"),
    (re.compile(r"(?<![a-z0-9])(\d{1,3})_?mm(?![a-z0-9])"), r"\1mm"),
)


@pytest.fixture
def v() -> Vocabulario:
    return Vocabulario(_SINONIMOS, _REGRAS, _RUIDO)


class TestBruto:
    def test_tira_acento_maiuscula_e_pontuacao(self):
        assert bruto("Ray-Ban Meta") == "ray_ban_meta"
        assert bruto('Televisión 50"') == "television_50"

    def test_o_enhe_espanhol_vira_n(self):
        # O NFKD do `bruto` ja trata o espanhol: "ñ" vira "n", que e o desejado
        # para chave (o vendedor escreve "nino" tanto quanto "niño", e as duas
        # grafias precisam cair na mesma chave).
        assert bruto("Niño") == "nino"
        assert bruto("Diseño Español") == "diseno_espanol"
        assert bruto("año") == bruto("ano")

    def test_nao_aplica_semantica(self):
        # `bruto` e o que a corroboracao usa no texto do vendedor: ela precisa
        # da mesma FORMA, mas sem perder palavra nenhuma.
        assert bruto("iPad Air 5, 256 GB") == "ipad_air_5_256_gb"

    def test_vazio_e_lixo_devolvem_vazio(self):
        assert bruto(None) == ""
        assert bruto("   ") == ""
        assert bruto("!!!") == ""

    def test_separador_nunca_duplica_nem_sobra_na_borda(self):
        assert bruto("  ---iPad---  Air  ") == "ipad_air"


class TestCompilarSinonimos:
    def test_a_chave_mais_longa_ganha(self):
        # Sem a ordem por comprimento, "ps" casaria antes de "ps_5" e o console
        # perderia a geracao.
        sin = {"ps": "playstation", "ps_5": "playstation_5"}
        rx = compilar_sinonimos(sin)
        assert rx.sub(lambda m: sin[m.group(1)], "ps_5") == "playstation_5"

    def test_a_borda_impede_casar_dentro_de_outro_token(self):
        sin = {"ps": "playstation"}
        rx = compilar_sinonimos(sin)
        assert rx.sub(lambda m: sin[m.group(1)], "psp") == "psp"
        assert rx.sub(lambda m: sin[m.group(1)], "ps_vita") == "playstation_vita"


class TestTemEco:
    def test_o_token_precisa_aparecer_inteiro(self):
        assert tem_eco("256gb", "ipad_air_5_256gb_wifi")
        assert tem_eco("256gb", "256gb")

    def test_a_borda_impede_casar_dentro_de_outro_numero(self):
        # A trava do ADR 0008 da OLX: sem as bordas de `_`, uma variante de
        # "256gb" acharia eco num anuncio de "1256gb" e entraria na chave sem
        # o vendedor ter dito nada.
        assert not tem_eco("256gb", "ipad_1256gb")
        assert not tem_eco("256gb", "ipad_256gbb")
        assert not tem_eco("gb", "256gb")

    def test_texto_vazio_nao_ecoa_nada(self):
        assert not tem_eco("256gb", "")


class TestCanonizacao:
    def test_tira_acento_maiuscula_e_pontuacao(self, v):
        assert v.canon("Ray-Ban Meta") == "ray_ban_meta"
        assert v.canon('Televisión 50"') == "tv_50"

    def test_remove_palavra_de_estado_e_de_venda(self, v):
        # Sem isto, o MESMO produto vira duas chaves so porque um vendedor
        # escreveu "nuevo" e o outro nao.
        assert v.canon("iPad Air 5 nuevo precintado") == "ipad_air_5"
        assert v.canon("PS5 usado, acepto tarjeta") == "playstation_5"

    def test_ordena_os_pedacos_quando_pedido(self, v):
        # E o que faz "256gb wifi" e "wifi 256gb" serem a mesma chave.
        assert v.canon("256gb wifi", ordenar=True) == v.canon("wifi 256gb", ordenar=True)
        assert v.canon("256gb wifi", ordenar=True) == "256gb_wifi"

    def test_nao_ordena_por_padrao(self, v):
        # No modelo a ordem carrega significado: "air 5" nao e "5 air".
        assert v.canon("ipad air 5") == "ipad_air_5"

    def test_ordenar_tira_repeticao(self, v):
        assert v.canon("wifi 256gb wifi", ordenar=True) == "256gb_wifi"

    def test_sinonimo_converge_as_grafias(self, v):
        alvo = v.canon("playstation 5")
        assert v.canon("PS5") == alvo
        assert v.canon("ps 5") == alvo
        assert v.canon("Play 5") == alvo

    def test_generacion_vira_numero(self, v):
        assert v.canon("iPad Air 5a generación") == "ipad_air_5"
        assert v.canon("iPad Air generación 5") == "ipad_air_5"

    def test_terabyte_vira_gigabyte(self, v):
        # 1 TB e 1024 GB sao o mesmo degrau de preco e nao podem ser 2 chaves.
        assert v.canon("1TB", ordenar=True) == "1024gb"
        assert v.canon("1 tb", ordenar=True) == v.canon("1024 GB", ordenar=True)

    def test_armazenamento_solto_cola(self, v):
        assert v.canon("256 GB", ordenar=True) == "256gb"

    def test_gb_de_um_digito_converge(self, v):
        # "8 GB" e "8GB" sao o mesmo cartao de memoria real.
        assert v.canon("8 GB") == v.canon("8GB") == "8gb"

    def test_con_e_sin_sobrevivem_a_limpeza(self, v):
        # "1tb con lector" e "1tb sin lector" sao PS5 normal e PS5 Digital,
        # dois precos distintos. Se "con" e "sin" fossem tratados como ruido,
        # os dois consoles cairiam na mesma chave e na mesma mediana.
        assert v.canon("1tb con lector", ordenar=True) != v.canon("1tb sin lector", ordenar=True)

    def test_vazio_devolve_vazio(self, v):
        assert v.canon(None) == ""
        assert v.canon("   ") == ""
        assert v.canon("!!!") == ""

    def test_filtrar_ruido_desligado_mantem_a_palavra(self):
        # Quem canoniza para procurar ECO no texto do vendedor precisa do
        # marcador que a chave descarta: o "km" de "98.000 km" e ruido na
        # chave e e justamente o que a busca por eco tem que encontrar.
        voc = Vocabulario({"kilometros": "km"}, (), frozenset({"km"}))
        assert voc.canon("98000 kilómetros") == "98000"
        assert voc.canon("98000 kilómetros", filtrar_ruido=False) == "98000_km"


class TestSinonimoAtePontoFixo:
    def test_sinonimo_encadeado_converge(self, v):
        # A substituicao de passe UNICO deixava "gafas rayban meta" e "gafas
        # ray-ban meta" em chaves diferentes: so a chave curta ("rayban" ->
        # "ray_ban") casava, e ela reescrevia o texto DEPOIS que o varredor ja
        # tinha passado pelo comeco, entao a chave longa
        # ("gafas_ray_ban_meta" -> "ray_ban_meta") nunca chegava a ser
        # tentada. Duas grafias da MESMA frase, duas chaves, cada uma juntando
        # poucos anuncios e nenhuma chegando aos comparaveis minimos.
        assert v.canon("gafas rayban meta") == v.canon("gafas ray-ban meta")
        assert v.canon("gafas rayban meta") == "ray_ban_meta"

    def test_sinonimo_de_frase_inteira_nao_duplica_a_cauda(self, v):
        # A entrada curta ("gafas_meta") casa so o comeco de "gafas meta
        # ray-ban" e deixa a cauda de fora; como esse "ray_ban" ja estava no
        # texto, ele sobra depois da troca e fabrica "ray_ban_meta_ray_ban". A
        # entrada de FRASE COMPLETA e o que faz as duas grafias convergirem.
        assert v.canon("Gafas Meta Ray-Ban") == v.canon("Ray-Ban Meta")

    def test_cadeia_de_tres_elos_ainda_converge(self):
        # Tres passes cobrem com folga as cadeias reais de vocabulario.
        voc = Vocabulario({"a": "b", "b": "c", "c": "d"}, (), frozenset())
        assert voc.canon("a") == "d"

    def test_ciclo_de_sinonimos_nao_trava(self):
        # Nada impede alguem de escrever duas entradas que se apontam. Sem o
        # teto de passes o pendulo travaria a canonizacao, e com ela a
        # extracao do lote inteiro. Com o teto, o resultado e uma das duas
        # grafias e a funcao TERMINA, que e o unico contrato que importa.
        voc = Vocabulario({"a": "b", "b": "a"}, (), frozenset())
        assert voc.canon("a") in {"a", "b"}
        assert voc.canon("b") in {"a", "b"}


class TestCortarCauda:
    def test_o_que_cabe_passa_inteiro(self):
        tokens = ["gen", "apple", "ipad", "air", "5", "256gb", "wifi"]
        assert cortar_cauda(tokens, 80) == "gen_apple_ipad_air_5_256gb_wifi"

    def test_corta_pela_cauda_da_lista(self):
        # Na chave FINA a configuracao e sempre a cauda, entao cortar do fim
        # descarta configuracao antes de tocar na chave grossa.
        assert cortar_cauda(["gen", "apple", "ipad", "256gb", "wifi"], 18) == ("gen_apple_ipad")

    def test_nunca_esvazia_a_lista(self):
        assert cortar_cauda(["gen", "x"], 3) == "gen"

    def test_token_unico_maior_que_o_limite_e_truncado_sem_sujeira(self):
        chave = cortar_cauda(["x" * 30], 10)
        assert chave == "x" * 10
        assert not chave.endswith("_")


class TestCortarComPrioridade:
    """As duas COLISOES que custaram achado critico na OLX."""

    CABECA = ["tv", "neo", "qled", "8k", "serie", "qn900d", "diseno", "infinito"]

    def test_o_que_cede_sai_antes_do_protegido(self):
        # COLISAO 1: cortando sempre pelo FIM da lista, uma marca ruidosa e
        # comprida comia o modelo inteiro, e iPad, MacBook e Watch da mesma
        # marca caiam todos na mesma chave grossa (mediana errada, alerta
        # falso).
        marca = [
            "apple",
            "store",
            "oficial",
            "autorizado",
            "distribuidor",
            "premium",
            "diamond",
            "elite",
        ]
        chaves = {
            cortar_com_prioridade("gen", marca, [modelo], 60)
            for modelo in ("ipad", "macbook", "watch")
        }
        assert len(chaves) == 3
        for chave in chaves:
            assert len(chave) <= 60

    def test_preserva_a_cauda_do_protegido(self):
        # COLISAO 2: a cauda do protegido carrega o discriminador real do
        # produto (tamanho de tela, capacidade, geracao). Cortada pela cauda,
        # "smart tv ... 65 pulgadas" e "... 85 pulgadas" perdem justo o
        # "65"/"85" e caem na mesma chave grossa.
        #
        # O limite e apertado de proposito: com folga o corte nem acontece e o
        # teste passaria sem exercitar nada.
        g65 = cortar_com_prioridade("gen", ["samsung"], [*self.CABECA, "65", "pulgadas"], 45)
        g85 = cortar_com_prioridade("gen", ["samsung"], [*self.CABECA, "85", "pulgadas"], 45)
        assert g65 != g85
        assert g65.endswith("65_pulgadas")
        assert g85.endswith("85_pulgadas")
        assert len(g65) <= 45 and len(g85) <= 45

    def test_a_cabeca_encolhe_antes_da_cauda(self):
        # A cabeca ajuda a reconhecer o produto no painel; a cauda distingue o
        # produto. Quem cede primeiro e a cabeca.
        chave = cortar_com_prioridade("gen", [], [*self.CABECA, "65", "pulgadas"], 40)
        assert chave.endswith("65_pulgadas")
        assert chave.startswith("gen_tv")
        assert len(chave) <= 40

    def test_corte_de_emergencia_nunca_esvazia_o_protegido(self):
        # Com o que cede zerado e a cabeca esgotada, a cauda cede um token por
        # vez pelo lado mais perto da cabeca, e nunca ate o fim.
        chave = cortar_com_prioridade("gen", ["marca"], ["alfa", "beta", "gama"], 12)
        assert chave == "gen_gama"

    def test_token_unico_gigante_e_truncado_em_vez_de_descartado(self):
        # Chave grossa truncada ainda distingue produtos entre si; chave
        # reduzida ao prefixo nao distingue nada e colide tudo.
        chave = cortar_com_prioridade("gen", [], ["x" * 200], 60)
        assert chave.startswith("gen_x")
        assert chave != "gen"
        assert len(chave) == 60
        assert not chave.endswith("_")

    def test_a_chave_nunca_e_so_o_prefixo(self):
        marca = [
            "apple",
            "store",
            "oficial",
            "autorizado",
            "distribuidor",
            "premium",
            "diamond",
            "elite",
        ]
        chave = cortar_com_prioridade("gen", marca, ["x" * 200], 60)
        assert chave != "gen"
        assert "x" in chave.removeprefix("gen_")
        assert len(chave) <= 60

    def test_e_deterministico(self):
        # A mesma entrada tem que produzir sempre a mesma chave: sem isso a
        # mediana compararia anuncios iguais contra chaves diferentes a cada
        # execucao.
        args = ("gen", ["samsung"], [*self.CABECA, "65", "pulgadas"], 60)
        assert cortar_com_prioridade(*args) == cortar_com_prioridade(*args)

    def test_protegido_de_um_ou_dois_tokens_e_todo_cauda(self):
        # Com 1 ou 2 tokens nao existe "meio" a cortar: o protegido inteiro JA
        # e a cauda.
        assert cortar_com_prioridade("gen", ["samsung"], ["rx", "580"], 60) == (
            "gen_samsung_rx_580"
        )
