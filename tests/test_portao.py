"""The alert gate: does this listing interest this search?"""

from app.ai.portao import (
    MOTIVO_ABAIXO_DO_TETO,
    MOTIVO_ACIMA_DA_BANDA,
    MOTIVO_BANDA_NAO,
    MOTIVO_BANDA_OK,
    MOTIVO_BANDA_SEM_NOTA,
    MOTIVO_FORA_DA_VARIANTE,
    MOTIVO_SEM_PRECO,
    MOTIVO_SEM_TETO_ABAIXO,
    MOTIVO_SUCATA,
    casa_variante,
    explica_alvo,
    no_alvo,
    padroes_de_variante,
)
from app.models import Analysis, Listing, Search


class TestCasaVariante:
    def test_lista_vazia_passa_tudo(self):
        """An empty list lets everything through."""
        assert casa_variante("", "qualquer_coisa", None) is True
        assert casa_variante(None, None, None) is True

    def test_curinga_de_sufixo_casa_a_familia_inteira(self):
        assert casa_variante("iphone_12_pro*", "iphone_12_pro_128", None) is True
        assert casa_variante("iphone_12_pro*", "iphone_12_pro_max_256", None) is True
        assert casa_variante("iphone_12_pro*", "iphone_13_mini_128", None) is False

    def test_virgula_e_quebra_de_linha_sao_o_mesmo_separador(self):
        lista = "iphone_12_pro*\niphone_12_pro_max*"
        assert casa_variante(lista, "iphone_12_pro_max_128", None) is True

    def test_negativo_vence_o_positivo(self):
        """Listings that declare Digital are out; those that declare nothing pass."""
        lista = "playstation_5_slim*, !*digital*, !*sin_lector*"
        assert casa_variante(lista, "playstation_5_slim", None) is True
        assert casa_variante(lista, "playstation_5_slim_digital", None) is False
        assert casa_variante(lista, "playstation_5_slim_sin_lector", None) is False

    def test_cai_para_a_chave_grossa_quando_a_fina_e_nula(self):
        """Requiring the fine key would silence products whose config is rarely stated."""
        assert casa_variante("rayban_meta_2*", None, "rayban_meta_2") is True

    def test_sem_nenhuma_das_duas_chaves_com_lista_preenchida_cala(self):
        """With a filter set, an unidentified listing cannot match it."""
        assert casa_variante("iphone_12_pro*", None, None) is False

    def test_lista_so_de_exclusoes_aceita_todo_o_resto(self):
        assert casa_variante("!*digital*", "playstation_5_slim", None) is True
        assert casa_variante("!*digital*", "playstation_5_digital", None) is False

    def test_padroes_de_variante_separa_positivos_de_negativos(self):
        pos, neg = padroes_de_variante("A*, !*b*,  , \n c")
        assert pos == ["a*", "c"]
        assert neg == ["*b*"]

    def test_filtro_do_arranque_casa_com_as_chaves_reais_do_ps5_generico(self):
        """The configured filter matches the keys the generic profile stores."""
        from app.products.generico import PROFILE
        from scripts.arranque_alvos import ALVOS

        filtro = next(alvo[6] for alvo in ALVOS if alvo[0] == "PS5 Slim")
        com_leitor = PROFILE.build_keys(
            {
                "marca": "Sony",
                "modelo": "PlayStation 5 Slim",
                "variante": "1TB con lector",
            }
        )
        sem_leitor = PROFILE.build_keys(
            {
                "marca": "Sony",
                "modelo": "PlayStation 5 Slim",
                "variante": "1TB sin lector",
            }
        )
        digital = PROFILE.build_keys(
            {
                "marca": "Sony",
                "modelo": "PlayStation 5 Slim Digital",
                "variante": "1TB",
            }
        )
        ps5_original = PROFILE.build_keys(
            {
                "marca": "Sony",
                "modelo": "PlayStation 5",
                "variante": "1TB con lector",
            }
        )

        assert casa_variante(filtro, com_leitor[0], com_leitor[1]) is True
        assert casa_variante(filtro, sem_leitor[0], sem_leitor[1]) is False
        assert casa_variante(filtro, digital[0], digital[1]) is False
        assert casa_variante(filtro, ps5_original[0], ps5_original[1]) is False


def _cenario(
    preco, score, teto=None, margem=25, variantes="", min_score=70, variant_key="iphone_12_pro_128"
):
    search = Search(
        name="alvo",
        url="u",
        api_params="{}",
        min_score=min_score,
        teto_eur=teto,
        margem_pct=margem,
        variantes_permitidas=variantes,
    )
    listing = Listing(id="x1", title="t", price=preco)
    analysis = Analysis(listing_id="x1", trigger="new", score=score, variant_key=variant_key)
    return search, listing, analysis


class TestOsSeisPassos:
    def test_sem_teto_se_comporta_exatamente_como_hoje(self):
        """With no ceiling, only the score decides."""
        assert no_alvo(*_cenario(200, 85)) is True
        assert no_alvo(*_cenario(200, 69)) is False
        assert explica_alvo(*_cenario(200, 69))[1] == MOTIVO_SEM_TETO_ABAIXO

    def test_abaixo_do_teto_fala_mesmo_sem_mediana(self):
        """Without a median the ceiling answers for the price."""
        ok, motivo = explica_alvo(*_cenario(100, None, teto=120))
        assert ok is True
        assert motivo == MOTIVO_ABAIXO_DO_TETO

    def test_no_teto_exato_ainda_fala(self):
        assert no_alvo(*_cenario(120, None, teto=120)) is True

    def test_na_banda_de_negociacao_o_score_confirma(self):
        """Ceiling 350 with a 25% margin puts the band up to 437.50."""
        assert no_alvo(*_cenario(400, 85, teto=350)) is True
        assert no_alvo(*_cenario(400, 60, teto=350)) is False
        assert explica_alvo(*_cenario(400, 60, teto=350))[1] == MOTIVO_BANDA_NAO

    def test_na_banda_sem_mediana_avisa_sem_nota(self):
        """Inside the band, a listing with no median still alerts, without a score."""
        assert explica_alvo(*_cenario(400, None, teto=350)) == (True, MOTIVO_BANDA_SEM_NOTA)

    def test_no_limite_exato_da_banda_ainda_e_banda(self):
        assert no_alvo(*_cenario(437.50, 85, teto=350)) is True
        assert no_alvo(*_cenario(437.51, 85, teto=350)) is False

    def test_acima_da_banda_cala_por_melhor_que_seja_a_nota(self):
        ok, motivo = explica_alvo(*_cenario(600, 99, teto=350))
        assert ok is False
        assert motivo == MOTIVO_ACIMA_DA_BANDA

    def test_sucata_cala_ate_de_graca(self):
        """Score 0 judges the device, so no price makes it an opportunity."""
        ok, motivo = explica_alvo(*_cenario(10, 0, teto=120))
        assert ok is False
        assert motivo == MOTIVO_SUCATA

    def test_variante_fora_da_lista_cala_antes_de_tudo(self):
        cenario = _cenario(
            50, 99, teto=120, variantes="iphone_12_pro*", variant_key="iphone_17_pro_max_256"
        )
        ok, motivo = explica_alvo(*cenario)
        assert ok is False
        assert motivo == MOTIVO_FORA_DA_VARIANTE

    def test_preco_zero_nao_e_pechincha(self):
        ok, motivo = explica_alvo(*_cenario(0, None, teto=120))
        assert ok is False
        assert motivo == MOTIVO_SEM_PRECO

    def test_no_alvo_e_explica_alvo_nunca_discordam(self):
        """The reason shown is the reason used for the decision."""
        for preco in (0, 50, 120, 300, 400, 437.50, 900):
            for score in (None, 0, 60, 85):
                for teto in (None, 120, 350):
                    c = _cenario(preco, score, teto=teto)
                    assert no_alvo(*c) is explica_alvo(*c)[0]


def _cenario_banda(preco, score, desconto, teto=150.0, margem=25, min_score=70):
    """Like `_cenario`, plus `discount_pct`, which the band reads."""
    search = Search(
        name="alvo",
        url="u",
        api_params="{}",
        min_score=min_score,
        teto_eur=teto,
        margem_pct=margem,
        variantes_permitidas="",
    )
    listing = Listing(id="x1", title="t", price=preco)
    analysis = Analysis(
        listing_id="x1",
        trigger="new",
        score=score,
        discount_pct=desconto,
        variant_key="watch_series_10",
    )
    return search, listing, analysis


class TestBandaNaoInverte:
    """Inside the band, a large discount must not silence the listing.

    The score curve drops past ~28% off to flag scams, so requiring
    `score >= min_score` would reject the cheapest listings.
    """

    def test_barato_demais_para_a_curva_ainda_alerta(self):
        """48% below the median alerts despite a low score."""
        ok, motivo = explica_alvo(*_cenario_banda(155.0, 27, 0.48))
        assert (ok, motivo) == (True, MOTIVO_BANDA_OK)

    def test_quem_ja_passava_pela_nota_continua_passando(self):
        """The condition is an OR, so a passing score still passes."""
        ok, motivo = explica_alvo(*_cenario_banda(180.0, 82, -0.05))
        assert (ok, motivo) == (True, MOTIVO_BANDA_OK)

    def test_acima_da_mediana_e_sem_nota_continua_calado(self):
        """The band is not a free pass."""
        ok, motivo = explica_alvo(*_cenario_banda(180.0, 40, -0.05))
        assert (ok, motivo) == (False, MOTIVO_BANDA_NAO)

    def test_sem_mediana_a_banda_ainda_depende_so_da_nota(self):
        """A missing `discount_pct` does not count as cheap."""
        ok, motivo = explica_alvo(*_cenario_banda(180.0, 40, None))
        assert (ok, motivo) == (False, MOTIVO_BANDA_NAO)

    def test_acima_da_banda_segue_calado_por_mais_barato_que_seja(self):
        """Ceiling plus margin is still a ceiling."""
        ok, motivo = explica_alvo(*_cenario_banda(200.0, 27, 0.60))
        assert (ok, motivo) == (False, MOTIVO_ACIMA_DA_BANDA)
