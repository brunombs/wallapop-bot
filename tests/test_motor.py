"""Testes do motor declarativo de chaves (`app/products/motor.py`).

O `Motor` daqui e de TESTE: o vocabulario espanhol abaixo nao pertence a perfil
nenhum (os seis chegam nas tarefas seguintes, cada um com o seu). O que se
exercita e o MECANISMO de montar chave, que e igual para todos os perfis sem
catalogo fechado.
"""

import re

import pytest

from app.products.canon import Vocabulario
from app.products.motor import _PREPOSICOES, Motor

# "con" e "sin" NUNCA entram no ruido: sao a diferenca entre PS5 normal e PS5
# Digital, dois precos distintos.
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
        "todo",
        "toda",
        "todos",
        "todas",
        "articulos",
        "articulo",
        "incluye",
    }
)

_SINONIMOS: dict[str, str] = {
    "ps5": "playstation_5",
    "ps_5": "playstation_5",
    "play_5": "playstation_5",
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

# O que ACOMPANHA a venda, barrado so na variante. "lector" NAO entra: e a
# diferenca entre PS5 normal e PS5 Digital, pelo mesmo motivo que "con"/"sin"
# ficam fora do ruido.
_ACOMPANHA = frozenset(
    {
        "caja",
        "embalaje",
        "precinto",
        "factura",
        "recibo",
        "manual",
        "garantia",
        "cargador",
        "cable",
        "fuente",
        "funda",
        "protector",
        "regalo",
    }
)

MARCA_GIGANTE = "Apple Store Oficial Autorizado Distribuidor Premium Diamond Elite Regalo"
MODELO_TV = "Smart TV Neo QLED 8K Serie QN900D Diseño Infinito Procesador Neural Quantum"


@pytest.fixture
def m() -> Motor:
    return Motor(
        prefixo="gen_",
        vocabulario=Vocabulario(_SINONIMOS, _REGRAS, _RUIDO),
        acompanha=_ACOMPANHA,
    )


class TestConfiguracao:
    def test_limites_das_colunas(self, m):
        # Os limites nascem com o tamanho das colunas de `app/models.py`.
        assert m.max_fina == 80
        assert m.max_grossa == 60

    def test_as_preposicoes_sao_espanholas(self):
        # Wallapop e Espanha: quem separa PS5 normal de PS5 Digital e
        # "con lector" contra "sin lector".
        assert _PREPOSICOES == ("con", "sin")

    def test_bruto_e_canon_saem_do_vocabulario(self, m):
        assert m.bruto("iPad Air 5, 256 GB") == "ipad_air_5_256_gb"
        assert m.canon("iPad Air 5, 256 GB") == "ipad_air_5_256gb"
        assert m.canon("wifi 256gb", ordenar=True) == "256gb_wifi"


class TestChaves:
    def test_chave_fina_e_grossa(self, m):
        fina, grossa, assumidas = m.build_keys(
            {"marca": "Apple", "modelo": "iPad Air 5", "variante": "256GB WiFi"}
        )
        assert fina == "gen_apple_ipad_air_5_256gb_wifi"
        assert grossa == "gen_apple_ipad_air_5"
        assert assumidas == []

    def test_a_geracao_no_modelo_separa_a_chave_grossa(self, m):
        # iPad Air 4 e Air 5 sao produtos de precos diferentes e nao podem
        # cair na mesma mediana.
        _, g4, _ = m.build_keys({"marca": "Apple", "modelo": "iPad Air 4"})
        _, g5, _ = m.build_keys({"marca": "Apple", "modelo": "iPad Air 5"})
        assert g4 != g5

    def test_capacidades_diferentes_compartilham_a_chave_grossa(self, m):
        # O outro lado: 64 e 256 da MESMA geracao se encontram no nivel grosso
        # quando faltar amostra no fino.
        _, g64, _ = m.build_keys({"marca": "Apple", "modelo": "iPad Air 5", "variante": "64GB"})
        _, g256, _ = m.build_keys({"marca": "Apple", "modelo": "iPad Air 5", "variante": "256GB"})
        assert g64 == g256 == "gen_apple_ipad_air_5"

    def test_a_ordem_da_variante_e_irrelevante(self, m):
        a, _, _ = m.build_keys({"marca": "Apple", "modelo": "iPad Air 5", "variante": "256GB WiFi"})
        b, _, _ = m.build_keys({"marca": "Apple", "modelo": "iPad Air 5", "variante": "WiFi 256GB"})
        assert a == b == "gen_apple_ipad_air_5_256gb_wifi"

    def test_sem_variante_nasce_direto_no_nivel_grosso(self, m):
        fina, grossa, _ = m.build_keys({"marca": "Meta", "modelo": "Ray-Ban Meta"})
        assert fina is None
        assert grossa == "gen_meta_ray_ban_meta"

    def test_sem_modelo_nao_produz_chave(self, m):
        # Marca sozinha ("Apple") descreveria desde um cabo ate um MacBook.
        assert m.build_keys({"marca": "Apple"}) == (None, None, [])
        assert m.build_keys({}) == (None, None, [])

    def test_variante_parcial_vira_assumida(self, m):
        _, _, assumidas = m.build_keys(
            {"modelo": "iPad Air 5", "variante": "256gb", "_variante_parcial": True}
        )
        assert assumidas == ["variante"]

    def test_o_prefixo_isola_o_perfil(self, m):
        fina, grossa, _ = m.build_keys({"modelo": "iPad Air 5", "variante": "256gb"})
        assert fina.startswith("gen_") and grossa.startswith("gen_")

    def test_sinonimo_encadeado_converge_tambem_na_chave_grossa(self, m):
        _, colado, _ = m.build_keys({"marca": "Meta", "modelo": "gafas rayban meta"})
        _, hifen, _ = m.build_keys({"marca": "Meta", "modelo": "gafas ray-ban meta"})
        assert colado == hifen == "gen_meta_ray_ban_meta"

    def test_label_e_legivel(self, m):
        assert m.label("gen_apple_ipad_air_5_256gb_wifi") == "apple ipad air 5 256gb wifi"
        assert m.label(None) == "sem chave"
        assert m.label("") == "sem chave"


class TestCortesEColisoes:
    def test_respeita_o_limite_das_colunas(self, m):
        fina, grossa, _ = m.build_keys(
            {
                "marca": MARCA_GIGANTE,
                "modelo": MODELO_TV + " de 85 pulgadas",
                "variante": "con marco infinito y procesador neural quantum 8k",
            }
        )
        assert len(grossa) <= 60
        assert fina is None or len(fina) <= 80

    def test_marca_ruidosa_nao_fragmenta_o_mesmo_produto(self, m):
        # A marca entra na chave so pelo PRIMEIRO token: a razao social inteira
        # e o nome curto caem na mesma chave grossa.
        #
        # O modelo e CURTO de proposito. Com um modelo longo, o corte por
        # prioridade descarta o `cede_primeiro` inteiro e as duas chaves ficam
        # iguais porque a marca SUMIU dos dois lados, e nao porque o corte em
        # um token funcionou: o teste passaria sem exercitar nada.
        _, curta, _ = m.build_keys({"marca": "Samsung", "modelo": "Galaxy S23 Ultra"})
        _, longa, _ = m.build_keys(
            {"marca": "Samsung Electronics Iberia Tienda Oficial", "modelo": "Galaxy S23 Ultra"}
        )
        assert curta == longa == "gen_samsung_galaxy_s23_ultra"
        # A marca esta na chave (nao sumiu no corte) e entrou so pelo primeiro
        # token.
        assert "samsung" in longa.split("_")
        for sobra in ("electronics", "iberia", "tienda", "oficial"):
            assert sobra not in longa.split("_")

    def test_marca_gigante_com_modelos_diferentes_nao_colide(self, m):
        chaves = {
            m.build_keys({"marca": MARCA_GIGANTE, "modelo": modelo})[1]
            for modelo in ("iPad", "MacBook", "Watch")
        }
        assert len(chaves) == 3
        for chave in chaves:
            assert len(chave) <= 60

    def test_tamanhos_de_tela_diferentes_nao_colidem(self, m):
        # COLISAO do achado critico: cortando a CAUDA do modelo, "65
        # pulgadas" e "85 pulgadas" perdiam justo o discriminador e as duas TVs
        # caiam na mesma chave grossa (mediana errada, alerta falso).
        _, g65, _ = m.build_keys({"marca": "Samsung", "modelo": MODELO_TV + " 65 pulgadas"})
        _, g85, _ = m.build_keys({"marca": "Samsung", "modelo": MODELO_TV + " 85 pulgadas"})
        assert g65 != g85
        assert len(g65) <= 60 and len(g85) <= 60

    def test_capacidades_diferentes_no_fim_do_modelo_nao_colidem(self, m):
        base = (
            "Videoconsola Edicion Limitada Coleccionista Serie Especial "
            "Pack Completo Almacenamiento"
        )
        _, g512, _ = m.build_keys({"marca": "Sony", "modelo": base + " 512gb"})
        _, g1024, _ = m.build_keys({"marca": "Sony", "modelo": base + " 1024gb"})
        assert g512 != g1024

    def test_a_chave_grossa_nunca_e_so_o_prefixo(self, m):
        _, grossa, _ = m.build_keys({"marca": MARCA_GIGANTE, "modelo": "x" * 200})
        assert grossa != "gen"
        assert len(grossa) <= 60
        assert "x" in grossa.removeprefix("gen_")
        assert not grossa.endswith("_")

    def test_e_deterministico(self, m):
        payload = {"marca": "Samsung", "modelo": MODELO_TV + " 65 pulgadas"}
        assert m.build_keys(payload)[1] == m.build_keys(payload)[1]

    def test_variante_comida_pela_truncagem_devolve_fina_nula(self, m):
        # A fina identica a grossa e a mesma semantica de "sem variante", e
        # devolve-la esconderia isso.
        #
        # Para o ramo existir o corte tem que ACONTECER de verdade: a chave
        # grossa ja ocupa quase os 80 caracteres da fina e o unico token da
        # variante e comprido demais para caber no que sobrou, entao
        # `cortar_cauda` come a variante inteira.
        variante = "esternocleidomastoideo"
        fina, grossa, _ = m.build_keys(
            {
                "marca": "Samsung",
                "modelo": MODELO_TV + " 65 pulgadas",
                "variante": variante,
            }
        )
        assert grossa == "gen_tv_neo_qled_8k_serie_qn900d_diseno_infinito_65_pulgadas"
        assert len(grossa) + 1 + len(variante) > m.max_fina
        assert fina is None


class TestLimpezaDaVariante:
    def test_a_variante_nao_repete_a_chave_grossa(self, m):
        fina, _, _ = m.build_keys(
            {"marca": "Logitech", "modelo": "MX Master 3S", "variante": "mx master 3s gris"}
        )
        assert fina == "gen_logitech_mx_master_3s_gris"

    def test_chave_copiada_no_campo_variante_cai_no_nivel_grosso(self, m):
        # O prompt afirma as chaves ja produzidas e pede para reproduzi-las, e
        # o modelo copia a CHAVE em vez de descrever o atributo. Como
        # `fina = grossa + variante`, marca e modelo se duplicavam dentro da
        # propria chave e o produto se repartia em variantes de 1 anuncio.
        fina, grossa, _ = m.build_keys(
            {
                "marca": "Logitech",
                "modelo": "MX Master 3S",
                "variante": "gen_logitech_mx_master_3s_caja",
            }
        )
        assert fina is None
        assert grossa == "gen_logitech_mx_master_3s"

    def test_resto_numerico_do_modelo_anterior_nao_fabrica_chave(self, m):
        # Caso real: um anuncio de MX Master 3S trouxe a variante do modelo
        # ANTERIOR. O descarte por igualdade tira "mx" e "master", mas o "3"
        # sobra e fabrica `..._3s_3_gris`, chave que nao descreve produto
        # nenhum.
        fina, _, _ = m.build_keys(
            {"marca": "Logitech", "modelo": "MX Master 3S", "variante": "mx master 3 gris"}
        )
        assert fina == "gen_logitech_mx_master_3s_gris"

    def test_medida_com_unidade_nao_e_confundida_com_resto_de_modelo(self, m):
        # A regra e estreita de proposito: so digito puro. Capacidade e medida
        # carregam unidade e precisam sobreviver.
        fina, _, _ = m.build_keys(
            {"marca": "Samsung", "modelo": "Smart TV Crystal", "variante": "55 pulgadas"}
        )
        assert "55" in fina
        fina, _, _ = m.build_keys(
            {"marca": "Apple", "modelo": "Apple Watch Series 9", "variante": "45mm gps"}
        )
        assert "45mm" in fina

    def test_o_que_acompanha_a_venda_nao_e_configuracao(self, m):
        # Anuncio com caixa custa mais caro: uma regua propria de "con caja"
        # nasceria inflada e o produto nunca mais acusaria oportunidade.
        assert (
            m.build_keys({"marca": "Logitech", "modelo": "MX Master 3S", "variante": "con caja"})[0]
            is None
        )
        assert (
            m.build_keys(
                {"marca": "Logitech", "modelo": "MX Master 3S", "variante": "todos los articulos"}
            )[0]
            is None
        )

    def test_a_configuracao_sobrevive_ao_que_acompanha(self, m):
        fina, _, _ = m.build_keys(
            {
                "marca": "Logitech",
                "modelo": "MX Master 3S",
                "variante": "gris con caja y factura",
            }
        )
        assert fina == "gen_logitech_mx_master_3s_gris"

    def test_as_grafias_do_mesmo_produto_convergem(self, m):
        chaves = {
            m.build_keys({"marca": "Logitech", "modelo": "MX Master 3S", "variante": v})[0]
            for v in (
                "gris",
                "gris con caja y factura",
                "mx master 3 gris",
                "Logitech MX Master 3S gris",
            )
        }
        assert chaves == {"gen_logitech_mx_master_3s_gris"}

    def test_caja_continua_identificando_produto_no_modelo(self, m):
        # A trava vale so na variante: no MODELO, "caja" e o produto.
        _, grossa, _ = m.build_keys({"marca": "JBL", "modelo": "Caja de sonido Boombox 3"})
        assert "caja" in grossa


class TestPreposicaoOrfa:
    """A preposicao so sobrevive se o token que ela introduz sobreviveu."""

    def test_preposicao_orfa_e_descartada(self, m):
        # "gris con caja y factura" perdia caja/factura e sobrava `con_gris`,
        # uma chave diferente do `gris` do vizinho: o mesmo produto em duas
        # medianas.
        fina, _, _ = m.build_keys(
            {
                "marca": "Logitech",
                "modelo": "MX Master 3S",
                "variante": "gris con caja",
            }
        )
        assert fina == "gen_logitech_mx_master_3s_gris"
        assert "con" not in fina.split("_")

    def test_a_preposicao_que_introduz_algo_sobrevive(self, m):
        con, _, _ = m.build_keys(
            {"marca": "Sony", "modelo": "PlayStation 5", "variante": "1tb con lector"}
        )
        sin, _, _ = m.build_keys(
            {"marca": "Sony", "modelo": "PlayStation 5", "variante": "1tb sin lector"}
        )
        assert con == "gen_sony_playstation_5_1024gb_con_lector"
        assert sin == "gen_sony_playstation_5_1024gb_lector_sin"
        assert con != sin


class TestPlacaDeVideo:
    """A marca que MONTA a placa nao e a identidade do produto.

    A mesma RX 580 e vendida por ASRock, Gigabyte, Sapphire e XFX a precos que
    nao se distinguem, e a marca na chave grossa transformava um produto em
    cinco. O que separa preco aqui e a MEMORIA, e ela e variante.
    """

    def test_montadores_diferentes_caem_na_mesma_chave_grossa(self, m):
        chaves = {
            m.build_keys({"marca": marca, "modelo": "RX 580", "variante": "8GB"})[1]
            for marca in ("ASRock", "Gigabyte", "Sapphire", "XFX", "PowerColor")
        }
        assert chaves == {"gen_amd_rx_580"}

    def test_a_memoria_continua_separando_as_variantes_reais(self, m):
        f4, g4, _ = m.build_keys({"marca": "ASRock", "modelo": "RX 580", "variante": "4GB"})
        f8, g8, _ = m.build_keys({"marca": "Gigabyte", "modelo": "RX 580", "variante": "8GB"})
        assert g4 == g8 == "gen_amd_rx_580"
        assert f4 == "gen_amd_rx_580_4gb"
        assert f8 == "gen_amd_rx_580_8gb"

    def test_memoria_escrita_no_modelo_vai_para_a_variante(self, m):
        fina, grossa, _ = m.build_keys({"marca": "ASRock", "modelo": "RX 580 8GB"})
        assert grossa == "gen_amd_rx_580"
        assert fina == "gen_amd_rx_580_8gb"

    def test_memoria_no_modelo_e_na_variante_nao_duplica_o_token(self, m):
        fina, _, _ = m.build_keys({"marca": "XFX", "modelo": "RX 580 8GB", "variante": "8gb"})
        assert fina == "gen_amd_rx_580_8gb"

    def test_nvidia_e_intel_tambem_saem_do_proprio_modelo(self, m):
        assert m.build_keys({"marca": "MSI", "modelo": "RTX 3060"})[1] == "gen_nvidia_rtx_3060"
        assert m.build_keys({"marca": "Zotac", "modelo": "GTX 1650"})[1] == "gen_nvidia_gtx_1650"
        assert m.build_keys({"marca": "Asus", "modelo": "Arc A750"})[1] == "gen_intel_arc_a750"

    def test_modelos_diferentes_da_mesma_marca_de_chip_nao_colidem(self, m):
        # Colisao custa mais caro que fragmentacao: juntar RX 580 com RX 6600
        # produz alerta falso, que e pior que silencio.
        assert (
            m.build_keys({"marca": "ASRock", "modelo": "RX 580"})[1]
            != m.build_keys({"marca": "ASRock", "modelo": "RX 6600"})[1]
        )

    def test_asus_que_nao_e_placa_de_video_mantem_a_marca(self, m):
        # Apagar "asus" em toda parte destruiria a chave de um monitor ou
        # portatil Asus, onde Asus e a marca de verdade.
        _, grossa, _ = m.build_keys({"marca": "Asus", "modelo": "ROG Strix G15"})
        assert grossa.startswith("gen_asus_")

    def test_memoria_sozinha_no_modelo_nao_vira_chave_de_toda_a_amd(self, m):
        # "8gb" sem linha nao identifica placa nenhuma, e `gen_amd` juntaria
        # todas as GPUs da AMD numa mediana so.
        _, grossa, _ = m.build_keys({"marca": "AMD", "modelo": "8GB"})
        assert grossa != "gen_amd"

    def test_chip_de_gpu_reconhece_e_recusa(self, m):
        assert m._chip_de_gpu("rx_580") == "amd"
        assert m._chip_de_gpu("radeon_6600") == "amd"
        assert m._chip_de_gpu("rtx_3060") == "nvidia"
        assert m._chip_de_gpu("geforce_1650") == "nvidia"
        assert m._chip_de_gpu("arc_a750") == "intel"
        assert m._chip_de_gpu("rog_strix_g15") is None


class TestCorroboracao:
    def test_variante_com_eco_passa_inteira(self, m):
        eff, ev = m.corroborate(
            {"modelo": "iPad Air 5", "variante": "256GB WiFi"},
            "ipad air 5 256 gb wifi impecable",
            "",
        )
        assert eff.get("variante") == "256GB WiFi"
        assert ev["variante"] == "text"
        assert "_variante_parcial" not in eff

    def test_pedaco_sem_eco_sai_da_chave(self, m):
        # A IA afirma variante a partir de nada, com conviccao. Sem esta
        # trava, a variante inventada cria uma chave fantasma que nunca junta
        # comparaveis e nunca alerta, em silencio.
        eff, ev = m.corroborate(
            {"modelo": "iPad Air 5", "variante": "256GB WiFi"},
            "ipad air 5 wifi, muy cuidado",
            "",
        )
        fina, _, assumidas = m.build_keys({**eff, "modelo": "iPad Air 5"})
        assert fina == "gen_ipad_air_5_wifi"
        assert assumidas == ["variante"]
        assert ev["variante"] == "text_parcial"

    def test_variante_toda_inventada_derruba_a_chave_fina(self, m):
        eff, ev = m.corroborate(
            {"modelo": "iPad Air 5", "variante": "1024GB móvil"},
            "vendo ipad air 5 en buen estado",
            "",
        )
        fina, grossa, assumidas = m.build_keys({**eff, "modelo": "iPad Air 5"})
        assert fina is None
        assert grossa == "gen_ipad_air_5"
        assert assumidas == ["variante"]
        assert ev["variante"] == "none"
        assert ev["confidence_cap"] == 0.5

    def test_o_eco_e_procurado_na_forma_canonica(self, m):
        # O vendedor escreve "256 GB" e a IA devolve "256gb": sem normalizar
        # os dois lados, uma variante correta viraria assumida.
        _, ev = m.corroborate({"variante": "256gb"}, "iPad con 256 GB de almacenamiento", "")
        assert ev["variante"] == "text"

    def test_atributo_estruturado_do_wallapop_nao_serve_de_eco(self, m):
        # `weak` sao os atributos auto-preenchidos da plataforma, que ja
        # mentiram chip no MacBook (ADR 0022 da OLX). Aceita-los tornaria a
        # checagem circular.
        _, ev = m.corroborate({"variante": "256gb"}, "vendo ipad", "memoria 256 gb")
        assert ev["variante"] == "none"

    def test_sem_variante_nao_mexe_em_nada(self, m):
        eff, ev = m.corroborate({"modelo": "iPad Air 5"}, "ipad air 5", "")
        assert eff == {"modelo": "iPad Air 5"}
        assert ev == {}

    def test_nunca_grava_a_chave_chip(self, m):
        # `evidence["chip"]` e o gatilho da curva paciente do score, e um
        # perfil sem catalogo nao merece aquela tolerancia a desconto.
        _, ev = m.corroborate({"variante": "256gb"}, "ipad air 5 256gb", "")
        assert "chip" not in ev

    def test_o_eco_nao_casa_dentro_de_outro_numero(self, m):
        # A borda de `tem_eco`: "256gb" nao pode achar eco em "1256gb".
        _, ev = m.corroborate({"variante": "256gb"}, "ipad air 5 1256gb", "")
        assert ev["variante"] == "none"


class TestAdjacenciaDoConESin:
    """O eco parcial nao pode embaralhar a variante.

    `build_keys` conta com a ADJACENCIA original para decidir se "con"/"sin"
    sobrevive (a preposicao so vale junto do token que ela introduz). Em ordem
    alfabetica o "sin" do PS5 Digital cai depois de "lector", fica orfao no fim
    da lista e e descartado: o console SEM lector (mais barato) iria parar na
    chave do console COM lector, e a mesma variante geraria chaves diferentes
    conforme o eco fosse total ou parcial.
    """

    DIGITAL = "playstation 5 digital 1tb sin lector"

    def _fina(self, m, variante, texto):
        eff, _ = m.corroborate(
            {"marca": "Sony", "modelo": "PlayStation 5", "variante": variante},
            texto,
            "",
        )
        fina, _, _ = m.build_keys({**eff, "marca": "Sony", "modelo": "PlayStation 5"})
        return fina

    def test_eco_parcial_e_eco_total_do_digital_dao_a_mesma_chave(self, m):
        # No parcial a IA acrescentou uma cor que o vendedor nao escreveu: o
        # que sobra e o mesmo console do eco total.
        parcial = self._fina(m, "1TB sin lector blanco", self.DIGITAL)
        total = self._fina(m, "1TB sin lector", self.DIGITAL)
        assert parcial == total == "gen_sony_playstation_5_1024gb_lector_sin"

    def test_o_digital_nao_cai_na_chave_do_ps5_estandar(self, m):
        # O PS5 com lector custa bem mais. Perder o "sin" punha o console
        # barato na mediana do caro, que nunca alerta e ainda a puxa para
        # baixo.
        estandar = self._fina(m, "1TB con lector", "playstation 5 1tb con lector de disco")
        digital = self._fina(m, "1TB sin lector blanco", self.DIGITAL)
        assert estandar == "gen_sony_playstation_5_1024gb_con_lector"
        assert digital != estandar

    def test_o_eco_parcial_continua_sendo_declarado_como_assumido(self, m):
        eff, ev = m.corroborate(
            {"modelo": "PlayStation 5", "variante": "1TB sin lector blanco"},
            self.DIGITAL,
            "",
        )
        assert ev["variante"] == "text_parcial"
        _, _, assumidas = m.build_keys({**eff, "modelo": "PlayStation 5"})
        assert assumidas == ["variante"]
