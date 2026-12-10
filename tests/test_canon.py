"""Tests for the canonicalization mechanism (`app/products/canon.py`).

The vocabulary here is test-only Spanish and belongs to no profile. The focus is
the mechanism, mainly the two key collisions `cortar_com_prioridade` prevents.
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

# Words about the condition or the sale, not the product. "con" and "sin" never
# go here: "1tb con lector" vs "1tb sin lector" is PS5 vs PS5 Digital.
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
        # NFKD in `bruto` maps "ñ" to "n", which is what the key needs: sellers
        # write "nino" as often as "niño".
        assert bruto("Niño") == "nino"
        assert bruto("Diseño Español") == "diseno_espanol"
        assert bruto("año") == bruto("ano")

    def test_bruto_so_normaliza_a_grafia_sem_sinonimos(self):
        # `bruto` is what corroboration uses on seller text: same form, no
        # words dropped.
        assert bruto("iPad Air 5, 256 GB") == "ipad_air_5_256_gb"

    def test_vazio_e_lixo_devolvem_vazio(self):
        assert bruto(None) == ""
        assert bruto("   ") == ""
        assert bruto("!!!") == ""

    def test_separador_nunca_duplica_nem_sobra_na_borda(self):
        assert bruto("  ---iPad---  Air  ") == "ipad_air"


class TestCompilarSinonimos:
    def test_a_chave_mais_longa_ganha(self):
        # Without length ordering, "ps" would match before "ps_5" and the
        # console would lose its generation.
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
        # Without the `_` boundaries, a "256gb" variant would echo inside
        # "1256gb" and enter the key without the seller saying it.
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
        # Otherwise the same product splits into two keys because one seller
        # wrote "nuevo".
        assert v.canon("iPad Air 5 nuevo precintado") == "ipad_air_5"
        assert v.canon("PS5 usado, acepto tarjeta") == "playstation_5"

    def test_ordena_os_pedacos_quando_pedido(self, v):
        # This makes "256gb wifi" and "wifi 256gb" the same key.
        assert v.canon("256gb wifi", ordenar=True) == v.canon("wifi 256gb", ordenar=True)
        assert v.canon("256gb wifi", ordenar=True) == "256gb_wifi"

    def test_nao_ordena_por_padrao(self, v):
        # In the model, order matters: "air 5" is not "5 air".
        assert v.canon("ipad air 5") == "ipad_air_5"

    def test_palavra_repetida_some_ao_ordenar(self, v):
        assert v.canon("wifi 256gb wifi", ordenar=True) == "256gb_wifi"

    def test_sinonimo_converge_as_grafias(self, v):
        alvo = v.canon("playstation 5")
        assert v.canon("PS5") == alvo
        assert v.canon("ps 5") == alvo
        assert v.canon("Play 5") == alvo

    def test_generacion_escrita_vira_so_o_numero(self, v):
        assert v.canon("iPad Air 5a generación") == "ipad_air_5"
        assert v.canon("iPad Air generación 5") == "ipad_air_5"

    def test_capacidade_em_tera_vira_giga(self, v):
        # 1 TB and 1024 GB are the same price tier.
        assert v.canon("1TB", ordenar=True) == "1024gb"
        assert v.canon("1 tb", ordenar=True) == v.canon("1024 GB", ordenar=True)

    def test_numero_separado_do_gb_vira_uma_palavra(self, v):
        assert v.canon("256 GB", ordenar=True) == "256gb"

    def test_gb_de_um_digito_converge(self, v):
        # "8 GB" and "8GB" are the same memory card.
        assert v.canon("8 GB") == v.canon("8GB") == "8gb"

    def test_con_e_sin_sobrevivem_a_limpeza(self, v):
        # "1tb con lector" and "1tb sin lector" are PS5 and PS5 Digital, two
        # prices. Treating "con"/"sin" as noise would merge their medians.
        assert v.canon("1tb con lector", ordenar=True) != v.canon("1tb sin lector", ordenar=True)

    def test_texto_vazio_ou_so_pontuacao_devolve_vazio(self, v):
        assert v.canon(None) == ""
        assert v.canon("   ") == ""
        assert v.canon("!!!") == ""

    def test_filtrar_ruido_desligado_mantem_a_palavra(self):
        # Echo search needs the marker the key drops: the "km" in "98.000 km"
        # is noise for the key and exactly what the echo must find.
        voc = Vocabulario({"kilometros": "km"}, (), frozenset({"km"}))
        assert voc.canon("98000 kilómetros") == "98000"
        assert voc.canon("98000 kilómetros", filtrar_ruido=False) == "98000_km"


class TestSinonimoAtePontoFixo:
    def test_sinonimo_encadeado_chega_a_mesma_forma(self, v):
        # A single-pass substitution left "gafas rayban meta" and "gafas ray-ban
        # meta" in different keys: the short entry rewrote the text after the
        # scanner had passed the start, so the long entry was never tried.
        assert v.canon("gafas rayban meta") == v.canon("gafas ray-ban meta")
        assert v.canon("gafas rayban meta") == "ray_ban_meta"

    def test_sinonimo_de_frase_inteira_nao_duplica_a_cauda(self, v):
        # The short entry ("gafas_meta") matches only the start and leaves the
        # tail, producing "ray_ban_meta_ray_ban". The full-phrase entry is what
        # makes both spellings converge.
        assert v.canon("Gafas Meta Ray-Ban") == v.canon("Ray-Ban Meta")

    def test_cadeia_de_tres_elos_ainda_converge(self):
        # Three passes cover the real vocabulary chains.
        voc = Vocabulario({"a": "b", "b": "c", "c": "d"}, (), frozenset())
        assert voc.canon("a") == "d"

    def test_ciclo_de_sinonimos_nao_trava(self):
        # Two entries may point at each other. The pass limit keeps the
        # canonicalization (and the whole batch extraction) from looping; the
        # only contract is that it terminates.
        voc = Vocabulario({"a": "b", "b": "a"}, (), frozenset())
        assert voc.canon("a") in {"a", "b"}
        assert voc.canon("b") in {"a", "b"}


class TestCortarCauda:
    def test_o_que_cabe_passa_inteiro(self):
        tokens = ["gen", "apple", "ipad", "air", "5", "256gb", "wifi"]
        assert cortar_cauda(tokens, 80) == "gen_apple_ipad_air_5_256gb_wifi"

    def test_corta_pela_cauda_da_lista(self):
        # In the fine key the configuration is always the tail, so cutting from
        # the end drops configuration before touching the coarse key.
        assert cortar_cauda(["gen", "apple", "ipad", "256gb", "wifi"], 18) == ("gen_apple_ipad")

    def test_nunca_esvazia_a_lista(self):
        assert cortar_cauda(["gen", "x"], 3) == "gen"

    def test_token_unico_maior_que_o_limite_e_truncado_sem_sujeira(self):
        chave = cortar_cauda(["x" * 30], 10)
        assert chave == "x" * 10
        assert not chave.endswith("_")


class TestCortarComPrioridade:
    """The two key collisions this function prevents."""

    CABECA = ["tv", "neo", "qled", "8k", "serie", "qn900d", "diseno", "infinito"]

    def test_o_que_cede_sai_antes_do_protegido(self):
        # Collision 1: always cutting from the end, a long noisy brand ate the
        # whole model, so iPad, MacBook and Watch shared one coarse key.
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
        # Collision 2: the protected tail holds the real discriminator (screen
        # size, capacity, generation). Cut from the tail, "65 pulgadas" and
        # "85 pulgadas" share a coarse key.
        #
        # The limit is tight so the cut actually happens.
        g65 = cortar_com_prioridade("gen", ["samsung"], [*self.CABECA, "65", "pulgadas"], 45)
        g85 = cortar_com_prioridade("gen", ["samsung"], [*self.CABECA, "85", "pulgadas"], 45)
        assert g65 != g85
        assert g65.endswith("65_pulgadas")
        assert g85.endswith("85_pulgadas")
        assert len(g65) <= 45 and len(g85) <= 45

    def test_a_cabeca_encolhe_antes_da_cauda(self):
        # The head helps recognize the product; the tail tells products apart.
        # The head gives way first.
        chave = cortar_com_prioridade("gen", [], [*self.CABECA, "65", "pulgadas"], 40)
        assert chave.endswith("65_pulgadas")
        assert chave.startswith("gen_tv")
        assert len(chave) <= 40

    def test_corte_de_emergencia_nunca_esvazia_o_protegido(self):
        # With the yielding part empty and the head exhausted, the tail drops one
        # token at a time from the side nearest the head, never all of it.
        chave = cortar_com_prioridade("gen", ["marca"], ["alfa", "beta", "gama"], 12)
        assert chave == "gen_gama"

    def test_token_unico_gigante_e_truncado_em_vez_de_descartado(self):
        # A truncated coarse key still tells products apart; a bare prefix
        # collides everything.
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

    def test_corte_repetido_devolve_o_mesmo_resultado(self):
        # The same input must always give the same key, or the median would
        # compare equal listings under different keys between runs.
        args = ("gen", ["samsung"], [*self.CABECA, "65", "pulgadas"], 60)
        assert cortar_com_prioridade(*args) == cortar_com_prioridade(*args)

    def test_protegido_de_um_ou_dois_tokens_e_todo_cauda(self):
        # With 1 or 2 tokens there is no middle to cut: the whole protected part
        # is already the tail.
        assert cortar_com_prioridade("gen", ["samsung"], ["rx", "580"], 60) == (
            "gen_samsung_rx_580"
        )
