"""A regua de preco: mediana aparada, referencia com fallback e curvas por evidencia.

Porte dos casos de DINHEIRO da OLX (tests/test_ai.py, test_referencia_no_banco.py,
test_cobertura_de_variante.py, test_amostra_vence_cobertura.py) com precos em euros
e rodando contra o SQLite de verdade, e nao contra um desvio: la aqueles testes
eram marcados `postgres` e pulavam por causa do `date_trunc`, o que deixou o nucleo
estatistico sem cobertura nenhuma no CI. Aqui `is_covered` usa `func.date`, entao
nao ha desvio a fazer.
"""
from __future__ import annotations

import json
from dataclasses import replace
from datetime import timedelta

import pytest

from app.ai.score import (
    COVERAGE_MIN_ADS,
    SCORE_VERSION,
    _bell,
    _strong_evidence,
    compute_pre_score,
    compute_reference,
    is_covered,
    reference_prices,
    rescore,
    score_analysis,
    trimmed_median,
)
from app.db import utcnow
from app.models import Analysis, Listing
from app.products import get_profile
from tests.factories import make_listing, make_search


# --- fabricas do arquivo -----------------------------------------------------

def _analise(session, listing, *, profile_key="iphone", variant_key=None,
             fallback_key=None, condition="bom", confidence=0.9,
             is_product=True, extracted=None, status="done") -> Analysis:
    analysis = Analysis(
        listing_id=listing.id, trigger="new", status=status,
        profile_key=profile_key, is_product=is_product,
        variant_key=variant_key, fallback_key=fallback_key,
        condition=condition, confidence=confidence,
        extracted=json.dumps(extracted or {}))
    session.add(analysis)
    session.flush()
    return analysis


def _comparavel(session, search, *, price, dias=5, profile_key="iphone",
                variant_key=None, fallback_key=None, condition="bom",
                is_product=True, discarded=False) -> Listing:
    """Um anuncio JA analisado, candidato a entrar na mediana."""
    quando = utcnow() - timedelta(days=dias)
    listing = make_listing(session, search, price=price, first_seen_at=quando,
                           last_seen_at=quando, discarded=discarded)
    _analise(session, listing, profile_key=profile_key, variant_key=variant_key,
             fallback_key=fallback_key, condition=condition,
             is_product=is_product)
    return listing


def _pontuar(price, ref, *, condition="bom", confidence=1.0, ref_kind="exact",
             extracted=None, shipping=False, profile_key="iphone") -> Analysis:
    """Um par (anuncio, analise) transiente, so para exercitar a curva."""
    listing = Listing(id="alvo", title="t", price=price, shipping=shipping)
    analysis = Analysis(
        listing_id="alvo", trigger="new", profile_key=profile_key,
        is_product=True, condition=condition, confidence=confidence,
        ref_price=ref, ref_count=10, ref_kind=ref_kind,
        extracted=json.dumps(extracted or {}))
    compute_pre_score(analysis, listing)
    return analysis


# --- mediana -----------------------------------------------------------------

class TestTrimmedMedian:
    def test_mediana_simples(self):
        assert trimmed_median([100.0, 200.0, 300.0]) == 200.0

    def test_apara_dez_por_cento_de_cada_ponta(self):
        # 1 EUR (golpe) e 100000 (delirio) ficam de fora: n=10, k=1.
        precos = [1.0, 400.0, 420.0, 440.0, 460.0, 480.0, 500.0, 520.0, 540.0,
                  100000.0]
        assert trimmed_median(precos) == 470.0

    def test_lista_curta_cai_para_a_mediana_simples(self):
        # n=5 => k=0: nada e aparado, e a lista curta nao vira lista vazia.
        assert trimmed_median([260.0, 280.0, 300.0, 320.0, 340.0]) == 300.0
        assert trimmed_median([200.0, 300.0]) == 250.0
        assert trimmed_median([200.0]) == 200.0

    def test_lista_vazia_nao_inventa_referencia(self):
        assert trimmed_median([]) is None


# --- quem entra na mediana ---------------------------------------------------

class TestReferencePrices:
    """Cada filtro isolado: um comparavel de CONTROLE ao lado do violador."""

    _KEY = "iphone_13_pro_128"

    def _chamar(self, session, excluir="nenhum", profile_key="iphone", cfg=None):
        return reference_prices(session, cfg, self._KEY, Analysis.variant_key,
                                excluir, profile_key, "bom")

    def test_fora_da_janela_de_90_dias_nao_conta(self, sf, cfg):
        with sf() as s:
            busca = make_search(s)
            _comparavel(s, busca, price=300.0, dias=5, variant_key=self._KEY)
            _comparavel(s, busca, price=999.0, dias=91, variant_key=self._KEY)
            assert self._chamar(s, cfg=cfg) == [300.0]

    def test_o_dia_90_exato_ja_esta_fora(self, sf, cfg):
        with sf() as s:
            busca = make_search(s)
            _comparavel(s, busca, price=300.0, dias=89, variant_key=self._KEY)
            _comparavel(s, busca, price=999.0, dias=90, variant_key=self._KEY)
            assert self._chamar(s, cfg=cfg) == [300.0]

    def test_piso_do_perfil_corta_preco_simbolico(self, sf, cfg):
        # iPhone: piso de 100 EUR, e a comparacao e ESTRITA (o proprio 100 fica
        # fora). "99 EUR" num iPhone e o "escribeme", nao um preco.
        with sf() as s:
            busca = make_search(s)
            _comparavel(s, busca, price=300.0, variant_key=self._KEY)
            _comparavel(s, busca, price=99.0, variant_key=self._KEY)
            _comparavel(s, busca, price=100.0, variant_key=self._KEY)
            assert self._chamar(s, cfg=cfg) == [300.0]

    def test_perfil_barato_baixa_o_piso(self, sf, cfg):
        # O generico vende produto de 30 EUR: com o piso do iPhone ele nunca
        # reuniria um comparavel sequer, em silencio.
        with sf() as s:
            busca = make_search(s, profile_key="generico")
            _comparavel(s, busca, price=30.0, profile_key="generico",
                        variant_key=self._KEY)
            _comparavel(s, busca, price=1.0, profile_key="generico",
                        variant_key=self._KEY)
            assert self._chamar(s, profile_key="generico", cfg=cfg) == [30.0]
            assert self._chamar(s, cfg=cfg) == []  # o mesmo anuncio, piso do iPhone

    @pytest.mark.parametrize("condicao", ["pecas", "defeito_grave"])
    def test_condicao_excluida_nao_vira_regua(self, sf, cfg, condicao):
        with sf() as s:
            busca = make_search(s)
            _comparavel(s, busca, price=300.0, variant_key=self._KEY)
            _comparavel(s, busca, price=999.0, variant_key=self._KEY,
                        condition=condicao)
            assert self._chamar(s, cfg=cfg) == [300.0]

    def test_descartado_e_nao_produto_ficam_fora(self, sf, cfg):
        with sf() as s:
            busca = make_search(s)
            _comparavel(s, busca, price=300.0, variant_key=self._KEY)
            _comparavel(s, busca, price=999.0, variant_key=self._KEY,
                        discarded=True)
            _comparavel(s, busca, price=888.0, variant_key=self._KEY,
                        is_product=False)
            assert self._chamar(s, cfg=cfg) == [300.0]

    def test_outro_perfil_nao_conta(self, sf, cfg):
        with sf() as s:
            busca = make_search(s)
            _comparavel(s, busca, price=300.0, variant_key=self._KEY)
            _comparavel(s, busca, price=999.0, variant_key=self._KEY,
                        profile_key="ipad")
            assert self._chamar(s, cfg=cfg) == [300.0]

    def test_o_proprio_anuncio_nao_se_compara_consigo(self, sf, cfg):
        with sf() as s:
            busca = make_search(s)
            _comparavel(s, busca, price=300.0, variant_key=self._KEY)
            eu = _comparavel(s, busca, price=999.0, variant_key=self._KEY)
            assert self._chamar(s, excluir=eu.id, cfg=cfg) == [300.0]

    def test_a_busca_de_origem_nao_fatia_a_amostra(self, sf, cfg):
        """A referencia e GLOBAL POR PERFIL: duas buscas sobrepostas somam.

        Era a decisao pendente da N:N. Agregar por busca dava medianas
        diferentes para o mesmo modelo, conforme a busca que tivesse visto o
        anuncio primeiro.
        """
        with sf() as s:
            uma = make_search(s, name="busca A")
            outra = make_search(s, name="busca B")
            _comparavel(s, uma, price=300.0, variant_key=self._KEY)
            _comparavel(s, outra, price=400.0, variant_key=self._KEY)
            assert sorted(self._chamar(s, cfg=cfg)) == [300.0, 400.0]

    def test_duas_analises_do_mesmo_anuncio_contam_uma_vez(self, sf, cfg):
        """Aqui um anuncio tem N analises (uma por gatilho), a OLX tinha uma.

        Sem a trava, o anuncio que sofreu queda de preco entra DUAS vezes na
        amostra e puxa a mediana para o proprio preco, que e justamente o
        anuncio que mais destoa do mercado.
        """
        with sf() as s:
            busca = make_search(s)
            caro = _comparavel(s, busca, price=900.0, variant_key=self._KEY)
            _analise(s, caro, variant_key=self._KEY)  # a analise da queda
            _comparavel(s, busca, price=300.0, variant_key=self._KEY)
            assert sorted(self._chamar(s, cfg=cfg)) == [300.0, 900.0]

    def test_a_analise_pendente_da_queda_nao_apaga_o_anuncio(self, sf, cfg):
        """Fila nao e retrato.

        A queda de preco enfileira uma analise SEM veredito. Se ela contasse
        como a mais nova, o anuncio sumiria da base de todo mundo ate o proximo
        lote rodar, e uma onda de quedas encolheria a amostra da variante
        inteira, calando os alertas dela em silencio.
        """
        with sf() as s:
            busca = make_search(s)
            caiu = _comparavel(s, busca, price=300.0, variant_key=self._KEY)
            _analise(s, caiu, is_product=None, variant_key=None,
                     condition=None, status="pending")
            assert self._chamar(s, cfg=cfg) == [300.0]

    def test_vale_a_analise_mais_NOVA_do_anuncio(self, sf, cfg):
        # A primeira analise dizia 128GB; a re-extracao corrigiu para 256GB. O
        # anuncio pertence a mediana do 256, e so a ela.
        with sf() as s:
            busca = make_search(s)
            corrigido = _comparavel(s, busca, price=500.0, variant_key=self._KEY)
            _analise(s, corrigido, variant_key="iphone_13_pro_256")
            assert self._chamar(s, cfg=cfg) == []
            assert reference_prices(s, cfg, "iphone_13_pro_256",
                                    Analysis.variant_key, "nenhum",
                                    "iphone", "bom") == [500.0]


# --- cobertura ---------------------------------------------------------------

class TestIsCovered:
    """Fluxo RECENTE, nao dois pingos espalhados em tres meses (ADR 0015)."""

    _KEY = "iphone_13_pro_128"

    def _chamar(self, session, cfg):
        return is_covered(session, cfg, "iphone", self._KEY,
                          Analysis.variant_key)

    def test_dois_dias_distintos_nos_ultimos_30_e_coberta(self, sf, cfg):
        with sf() as s:
            busca = make_search(s)
            _comparavel(s, busca, price=300.0, dias=5, variant_key=self._KEY)
            _comparavel(s, busca, price=310.0, dias=10, variant_key=self._KEY)
            assert self._chamar(s, cfg) is True

    def test_dois_dias_fora_dos_30_mas_dentro_dos_90_nao_e_coberta(self, sf, cfg):
        with sf() as s:
            busca = make_search(s)
            _comparavel(s, busca, price=300.0, dias=40, variant_key=self._KEY)
            _comparavel(s, busca, price=310.0, dias=60, variant_key=self._KEY)
            assert self._chamar(s, cfg) is False

    def test_dois_anuncios_no_MESMO_dia_nao_bastam(self, sf, cfg):
        with sf() as s:
            busca = make_search(s)
            _comparavel(s, busca, price=300.0, dias=3, variant_key=self._KEY)
            _comparavel(s, busca, price=310.0, dias=3, variant_key=self._KEY)
            assert self._chamar(s, cfg) is False

    def test_valvula_do_primeiro_dia_continua_na_janela_de_90(self, sf, cfg):
        # O baseline de uma busca nova traz centenas de anuncios num dia so, e
        # ficaria 24h mudo sem esta valvula. Carona nenhuma chega perto.
        with sf() as s:
            busca = make_search(s)
            for _ in range(COVERAGE_MIN_ADS):
                _comparavel(s, busca, price=300.0, dias=40,
                            variant_key=self._KEY)
            assert self._chamar(s, cfg) is True

    def test_condicao_ruim_ainda_e_fluxo(self, sf, cfg):
        # Cobertura e propriedade da VARIANTE, nao do anuncio: um fluxo de
        # anuncios ruins ainda e um fluxo. O que ele nao da e mediana.
        with sf() as s:
            busca = make_search(s)
            _comparavel(s, busca, price=1.0, dias=5, variant_key=self._KEY,
                        condition="pecas")
            _comparavel(s, busca, price=1.0, dias=10, variant_key=self._KEY,
                        condition="pecas")
            assert self._chamar(s, cfg) is True


# --- referencia --------------------------------------------------------------

class TestComputeReference:
    _VARIANT = "iphone_13_pro_128"
    _FALLBACK = "iphone_13_pro"

    def _alvo(self, session, busca, *, price=250.0, variant=None, fallback=None):
        listing = make_listing(session, busca, price=price)
        analysis = _analise(session, listing, variant_key=variant,
                            fallback_key=fallback)
        return listing, analysis

    def test_cinco_na_chave_fina_dao_mediana_exata(self, sf, cfg):
        with sf() as s:
            busca = make_search(s)
            listing, analysis = self._alvo(s, busca, variant=self._VARIANT,
                                           fallback=self._FALLBACK)
            for i, preco in enumerate([280.0, 300.0, 260.0, 320.0, 340.0]):
                _comparavel(s, busca, price=preco, dias=5 + i,
                            variant_key=self._VARIANT,
                            fallback_key=self._FALLBACK)
            compute_reference(s, cfg, listing, analysis)
        assert analysis.ref_kind == "exact"
        assert analysis.ref_price == 300.0
        assert analysis.ref_count == 5

    def test_a_chave_fina_magra_nao_cai_para_a_grossa(self, sf, cfg):
        with sf() as s:
            busca = make_search(s)
            listing, analysis = self._alvo(s, busca, variant=self._VARIANT,
                                           fallback=self._FALLBACK)
            _comparavel(s, busca, price=200.0, dias=3, variant_key=self._VARIANT)
            _comparavel(s, busca, price=210.0, dias=10, variant_key=self._VARIANT)
            for i, preco in enumerate([150.0, 160.0, 170.0, 180.0, 190.0]):
                _comparavel(s, busca, price=preco, dias=4 + i,
                            fallback_key=self._FALLBACK)
            compute_reference(s, cfg, listing, analysis)
        assert analysis.ref_kind == "none"
        assert analysis.ref_price is None
        assert analysis.ref_count == 2

    def test_sem_amostra_mas_com_fluxo_espera(self, sf, cfg):
        with sf() as s:
            busca = make_search(s)
            listing, analysis = self._alvo(s, busca, variant=self._VARIANT,
                                           fallback=self._FALLBACK)
            _comparavel(s, busca, price=190.0, dias=3, variant_key=self._VARIANT)
            _comparavel(s, busca, price=195.0, dias=10, variant_key=self._VARIANT)
            for i, preco in enumerate([170.0, 175.0, 180.0]):
                _comparavel(s, busca, price=preco, dias=4 + i,
                            fallback_key=self._FALLBACK)
            compute_reference(s, cfg, listing, analysis)
        assert analysis.ref_kind == "none"
        assert analysis.ref_price is None
        # Existindo chave fina, a grossa nao e comparavel: o parcial seguro e 2.
        assert analysis.ref_count == 2

    def test_sem_amostra_e_sem_fluxo_e_carona(self, sf, cfg):
        with sf() as s:
            busca = make_search(s)
            listing, analysis = self._alvo(s, busca, variant="iphone_15_pro_max_1024",
                                           fallback="iphone_15_pro_max")
            compute_reference(s, cfg, listing, analysis)
        assert analysis.ref_kind == "carona"
        assert analysis.ref_price is None
        assert analysis.ref_count == 0

    def test_amostra_pronta_vence_a_cobertura(self, sf, cfg):
        """Quem ja reuniu comparaveis nao precisa de licenca do fluxo.

        O baseline de uma busca nova entra todo no MESMO dia: nem os 2 dias
        distintos nem os 50 anuncios da valvula. Enquanto a cobertura vinha
        primeiro, ela vetava mediana pronta e a busca nascia muda.
        """
        with sf() as s:
            busca = make_search(s)
            listing, analysis = self._alvo(s, busca, variant=self._VARIANT)
            for preco in (280.0, 300.0, 260.0, 320.0, 340.0):
                _comparavel(s, busca, price=preco, dias=0,
                            variant_key=self._VARIANT)
            compute_reference(s, cfg, listing, analysis)
        assert analysis.ref_kind == "exact"
        assert analysis.ref_price == 300.0

    def test_exatamente_cinco_ja_e_amostra(self, sf, cfg):
        """A borda de `ref_min_samples`: 4 esperam, 5 pontuam."""
        with sf() as s:
            busca = make_search(s)
            listing, analysis = self._alvo(s, busca, variant=self._VARIANT)
            for i in range(4):
                _comparavel(s, busca, price=300.0, dias=i,
                            variant_key=self._VARIANT)
            compute_reference(s, cfg, listing, analysis)
            assert (analysis.ref_kind, analysis.ref_count) == ("none", 4)
            _comparavel(s, busca, price=300.0, dias=9, variant_key=self._VARIANT)
            compute_reference(s, cfg, listing, analysis)
        assert (analysis.ref_kind, analysis.ref_count) == ("exact", 5)

    def test_variante_exata_magra_nao_mistura_capacidades_no_fallback(self,
                                                                     sf, cfg):
        """128 GB sem amostra nao pode herdar a mediana de 256/512 GB."""
        with sf() as s:
            busca = make_search(s)
            listing, analysis = self._alvo(s, busca, variant=self._VARIANT,
                                           fallback=self._FALLBACK)
            for i, preco in enumerate((380.0, 390.0, 400.0, 410.0)):
                _comparavel(s, busca, price=preco, dias=1 + i,
                            variant_key=self._VARIANT,
                            fallback_key=self._FALLBACK)
            for i, preco in enumerate((700.0, 720.0, 740.0, 760.0, 780.0)):
                _comparavel(s, busca, price=preco, dias=10 + i,
                            variant_key="iphone_13_pro_512",
                            fallback_key=self._FALLBACK)

            compute_reference(s, cfg, listing, analysis)

        assert analysis.ref_kind == "none"
        assert analysis.ref_price is None
        assert analysis.ref_count == 4

    def test_condicao_saudavel_usa_o_conjunto_saudavel_inteiro(self, sf, cfg):
        """`excelente` compara com TODA a faixa saudavel, nao so consigo mesma.

        Politica trocada em 02/09/2026 (SCORE_VERSION 4 -> 5). A versao anterior
        mandava cada classe saudavel comparar so com a propria, e o efeito era o
        oposto do pretendido: `excelente` e a condicao declarada mais comum,
        entao o balde mais ESTREITO era justamente o de quem tinha informacao —
        quem declarava estado recebia a regua mais fina e mais volatil, e muitas
        vezes nem alcancava `ref_min_samples`.

        Medido no acervo vivo, no PS5 Slim 1TB: 22 comparaveis viravam 5 (o
        minimo aceito, onde `trimmed_median` nem apara), e a mediana caia de
        350 EUR para 335 EUR. O anuncio de 335 aparecia como "0% abaixo" de um
        mercado que na verdade pedia 350.

        A separacao que importa continua de pe, e e o
        `test_defeito_nao_entra_na_amostra_saudavel` logo abaixo que a guarda:
        classe de DEFEITO nao se mistura com aparelho saudavel.
        """
        with sf() as s:
            busca = make_search(s)
            listing, analysis = self._alvo(s, busca, variant=self._VARIANT)
            analysis.condition = "excelente"
            for i, preco in enumerate((410.0, 420.0, 430.0, 440.0)):
                _comparavel(s, busca, price=preco, dias=1 + i,
                            variant_key=self._VARIANT,
                            condition="excelente")
            for preco in (300.0, 310.0, 320.0, 330.0, 340.0):
                _comparavel(s, busca, price=preco, variant_key=self._VARIANT,
                            condition="bom")

            compute_reference(s, cfg, listing, analysis)

        # 4 excelentes + 5 bons = 9 precos; sem aparo (n < 10), a mediana e o 5o
        assert analysis.ref_kind == "exact"
        assert analysis.ref_count == 9
        assert analysis.ref_price == 340.0

    def test_unknown_entra_na_amostra_saudavel(self, sf, cfg):
        """O maior grupo do acervo deixa de ser invisivel para o preco.

        `unknown` quer dizer "o texto nao falou de conservacao", e nao "o
        aparelho e ruim" — o menu de estado do Wallapop fica fora do prompt de
        proposito, entao vendedor que nao escreve sobre estado cai aqui. No PS5
        Slim 1TB do acervo vivo, `unknown` era o MAIOR grupo (11 de 22) e o mais
        caro (mediana 365 EUR), e nao entrava em mediana nenhuma.
        """
        with sf() as s:
            busca = make_search(s)
            listing, analysis = self._alvo(s, busca, variant=self._VARIANT)
            analysis.condition = "excelente"
            for i, preco in enumerate((300.0, 310.0)):
                _comparavel(s, busca, price=preco, dias=1 + i,
                            variant_key=self._VARIANT, condition="excelente")
            for i, preco in enumerate((400.0, 410.0, 420.0)):
                _comparavel(s, busca, price=preco, dias=5 + i,
                            variant_key=self._VARIANT, condition="unknown")

            compute_reference(s, cfg, listing, analysis)

        assert analysis.ref_count == 5
        assert analysis.ref_price == 400.0

    def test_defeito_nao_entra_na_amostra_saudavel(self, sf, cfg):
        """A trava que a mudanca acima NAO pode ter afrouxado.

        Alargar a faixa saudavel nao vale para classe de defeito: aparelho com
        defeito derrubando a mediana de um saudavel e exatamente o que o
        comentario de `reference_prices` existe para impedir.
        """
        with sf() as s:
            busca = make_search(s)
            listing, analysis = self._alvo(s, busca, variant=self._VARIANT)
            analysis.condition = "excelente"
            for i, preco in enumerate((410.0, 420.0, 430.0, 440.0)):
                _comparavel(s, busca, price=preco, dias=1 + i,
                            variant_key=self._VARIANT, condition="excelente")
            for preco in (100.0, 110.0, 120.0, 130.0, 140.0):
                _comparavel(s, busca, price=preco, variant_key=self._VARIANT,
                            condition="regular")

            compute_reference(s, cfg, listing, analysis)

        assert analysis.ref_count == 4  # so os 4 excelentes
        assert analysis.ref_price is None  # abaixo de ref_min_samples

    @pytest.mark.parametrize("condition", [None, "unknown"])
    def test_condicao_desconhecida_usa_apenas_comparaveis_saudaveis(
            self, sf, cfg, condition):
        """Ausencia de condicao nao mistura defeitos na mediana saudavel."""
        with sf() as s:
            busca = make_search(s)
            listing, analysis = self._alvo(s, busca, variant=self._VARIANT)
            analysis.condition = condition
            for i, (preco, saudavel) in enumerate([
                (300.0, "bom"), (310.0, "excelente"), (320.0, "novo"),
                (330.0, "bom"), (340.0, "excelente"),
            ]):
                _comparavel(s, busca, price=preco, dias=i,
                            variant_key=self._VARIANT, condition=saudavel)
            for i, ruim in enumerate(("regular", "defeito_leve"), start=10):
                _comparavel(s, busca, price=120.0, dias=i,
                            variant_key=self._VARIANT, condition=ruim)

            compute_reference(s, cfg, listing, analysis)

        assert analysis.ref_kind == "exact"
        assert analysis.ref_price == 320.0
        assert analysis.ref_count == 5

    def test_defeito_leve_sem_custo_conhecido_nao_inventa_ajuste(self, sf, cfg):
        with sf() as s:
            busca = make_search(s)
            listing, analysis = self._alvo(s, busca, variant=self._VARIANT)
            analysis.condition = "defeito_leve"
            analysis.extracted = json.dumps({"defects": ["defeito incomum"]})
            for i in range(5):
                _comparavel(s, busca, price=400.0, dias=i,
                            variant_key=self._VARIANT, condition="bom")

            compute_reference(s, cfg, listing, analysis)

        assert analysis.ref_kind == "none"
        assert analysis.ref_price is None
        assert analysis.ref_count == 5


class TestScore001CasosComerciais:
    """Vereditos 1-9 do dono do bot, no limite de SCORE-001."""

    _VARIANT = "iphone_13_pro_128"

    def _pontuar_caso(self, session, busca, *, price, condition="bom",
                      extracted=None, is_product=True):
        listing = make_listing(session, busca, price=price, shipping=True)
        analysis = _analise(
            session, listing, variant_key=self._VARIANT,
            fallback_key="iphone_13_pro", condition=condition,
            confidence=1.0, is_product=is_product, extracted=extracted,
        )
        for i in range(5):
            _comparavel(session, busca, price=400.0, dias=i,
                        variant_key=self._VARIANT,
                        fallback_key="iphone_13_pro", condition="bom")
        score_analysis(session, cfg=self._cfg, listing=listing,
                       analysis=analysis)
        return analysis

    @pytest.fixture(autouse=True)
    def _recebe_cfg(self, cfg):
        self._cfg = cfg

    def test_1_saudavel_usa_mesma_variante_capacidade_e_condicao(self, sf):
        with sf() as s:
            busca = make_search(s)
            listing = make_listing(s, busca, price=320.0, shipping=True)
            analysis = _analise(s, listing, variant_key=self._VARIANT,
                                fallback_key="iphone_13_pro", condition="bom",
                                confidence=1.0)
            for i in range(5):
                _comparavel(s, busca, price=400.0, dias=i,
                            variant_key=self._VARIANT,
                            fallback_key="iphone_13_pro", condition="bom")
            for i in range(5):
                _comparavel(s, busca, price=180.0, dias=10 + i,
                            variant_key=self._VARIANT,
                            fallback_key="iphone_13_pro",
                            condition="defeito_leve")

            score_analysis(s, self._cfg, listing, analysis)

        assert analysis.ref_kind == "exact"
        assert analysis.ref_price == 400.0
        assert analysis.discount_pct == 0.2
        assert analysis.score == 84

    def test_2_face_id_quebrado_sem_desconto_suficiente_nao_alerta(self, sf):
        with sf() as s:
            analysis = self._pontuar_caso(
                s, make_search(s), price=280.0, condition="defeito_leve",
                extracted={"flags": ["face_id_inoperante"]},
            )
        assert analysis.ref_price == 280.0  # 400 - custo estimado de 120 EUR
        assert analysis.discount_pct == 0.0
        assert analysis.score < 70

    def test_3_face_id_quebrado_com_desconto_excepcional_alerta_com_nota(self,
                                                                        sf):
        with sf() as s:
            analysis = self._pontuar_caso(
                s, make_search(s), price=210.0, condition="defeito_leve",
                extracted={"flags": ["face_id_inoperante"]},
            )
        assert analysis.ref_price == 280.0
        assert analysis.discount_pct == 0.25
        assert analysis.score >= 70
        assert "face_id_inoperante" in json.loads(analysis.extracted)["flags"]

    def test_4_bateria_degradada_reduz_referencia_antes_da_margem(self, sf):
        with sf() as s:
            analysis = self._pontuar_caso(
                s, make_search(s), price=256.0, condition="defeito_leve",
                extracted={"battery_health_pct": 75},
            )
        assert analysis.ref_price == 320.0  # 400 - troca estimada em 80 EUR
        assert analysis.discount_pct == 0.2
        assert analysis.score == 84

    def test_5_tela_trincada_reduz_referencia_antes_da_margem(self, sf):
        with sf() as s:
            analysis = self._pontuar_caso(
                s, make_search(s), price=224.0, condition="defeito_leve",
                extracted={"flags": ["pantalla_rota"]},
            )
        assert analysis.ref_price == 280.0  # 400 - troca estimada em 120 EUR
        assert analysis.discount_pct == 0.2
        assert analysis.score == 84

    def test_6_peca_nao_original_reduz_referencia_e_preserva_nota(self, sf):
        with sf() as s:
            analysis = self._pontuar_caso(
                s, make_search(s), price=256.0, condition="defeito_leve",
                extracted={"flags": ["pantalla_cambiada"]},
            )
        assert analysis.ref_price == 320.0  # desvalorizacao estimada em 80 EUR
        assert analysis.discount_pct == 0.2
        assert analysis.score == 84
        assert "pantalla_cambiada" in json.loads(analysis.extracted)["flags"]

    @pytest.mark.parametrize("flag", ["icloud_bloqueado", "imei_bloqueado"])
    def test_7_bloqueio_icloud_ou_imei_nunca_alerta(self, sf, flag):
        with sf() as s:
            analysis = self._pontuar_caso(
                s, make_search(s), price=120.0, condition="defeito_grave",
                extracted={"flags": [flag]},
            )
        assert analysis.score == 0

    def test_8_aparelho_que_nao_liga_nunca_alerta(self, sf):
        with sf() as s:
            analysis = self._pontuar_caso(
                s, make_search(s), price=120.0, condition="defeito_grave",
                extracted={"flags": ["no_enciende"]},
            )
        assert analysis.score == 0

    def test_9_replica_nunca_alerta(self, sf):
        with sf() as s:
            analysis = self._pontuar_caso(
                s, make_search(s), price=120.0, is_product=False,
                extracted={"flags": ["replica"]},
            )
        assert analysis.status == "skipped"
        assert analysis.score is None


# --- curvas ------------------------------------------------------------------

class TestCurvas:
    """Os quatro pontos que separam oportunidade de golpe (ADR 0008 da OLX)."""

    def test_o_pico_e_o_mesmo_nas_duas_curvas(self):
        # ate 28% de desconto as curvas sao identicas: a evidencia so muda o
        # que acontece DEPOIS do pico.
        assert _bell(0.28) == 90.0
        assert _bell(0.28, trusted=True) == 90.0

    def test_42_por_cento_sem_evidencia_forte_cai_para_52(self):
        assert _bell(0.42) == pytest.approx(52.0)

    def test_42_por_cento_com_evidencia_forte_segue_alertando(self):
        # interpolacao entre (0.28, 90) e (0.45, 80)
        assert _bell(0.42, trusted=True) == pytest.approx(81.7647, abs=0.001)

    def test_80_por_cento_e_suspeito_ate_corroborado(self):
        # golpista tambem escreve spec no titulo
        assert _bell(0.80, trusted=True) == 32.0

    def test_fora_das_pontas_nao_extrapola(self):
        assert _bell(-1.0) == 18.0
        assert _bell(2.0) == 8.0
        assert _bell(2.0, trusted=True) == 20.0

    def test_a_curva_paciente_muda_a_nota_fim_a_fim(self):
        forte = {"evidence": {"model": "text"}}
        desconfiada = _pontuar(232.0, 400.0)
        paciente = _pontuar(232.0, 400.0, extracted=forte, shipping=True)
        assert desconfiada.discount_pct == 0.42
        assert desconfiada.score == 52
        # 81,76 arredondado: com confianca 1,0 o multiplicador e exatamente 1
        assert paciente.score == 82


class TestStrongEvidence:
    """A cauda de desconto so abre para quem PROVOU o que e."""

    def _abre(self, **kw) -> bool:
        dados = {"evidence": {"model": "text"}}
        dados.update(kw.pop("extracted", {}))
        listing = Listing(id="x", title="t", price=100.0,
                          shipping=kw.pop("shipping", True))
        analysis = Analysis(listing_id="x", trigger="new", is_product=True,
                            condition=kw.pop("condition", "bom"),
                            confidence=kw.pop("confidence", 0.9),
                            extracted=json.dumps(dados))
        return _strong_evidence(listing, analysis)

    def test_modelo_ecoado_no_texto_com_envio_abre(self):
        assert self._abre() is True

    def test_envio_desconhecido_nao_abre(self):
        # None e ausencia do campo no payload, nao uma promessa de envio: a
        # compra protegida e o que neutraliza o golpe de pagamento.
        assert self._abre(shipping=None) is False

    def test_sem_envio_nao_abre(self):
        assert self._abre(shipping=False) is False

    def test_evidencia_so_no_campo_estruturado_nao_abre(self):
        assert self._abre(extracted={"evidence": {"model": "props"}}) is False

    def test_variante_do_generico_nunca_alcanca_a_curva_paciente(self):
        # o motor declarativo grava `variante`, e de proposito: perfil sem
        # catalogo por tras nao merece a tolerancia a desconto grande.
        assert self._abre(extracted={"evidence": {"variante": "text"}}) is False

    def test_geracao_ecoada_abre_para_o_watch(self):
        assert self._abre(extracted={"evidence": {"geracao": "text"}}) is True

    def test_defeito_declarado_fecha(self):
        assert self._abre(extracted={"defects": ["pantalla rota"]}) is False

    def test_inconsistencia_fecha(self):
        assert self._abre(extracted={"inconsistencies": ["titulo x campo"]}) is False

    def test_confianca_baixa_fecha(self):
        assert self._abre(confidence=0.69) is False
        assert self._abre(confidence=0.7) is True

    @pytest.mark.parametrize("condicao",
                             ["pecas", "defeito_grave", "defeito_leve"])
    def test_condicao_com_defeito_fecha(self, condicao):
        assert self._abre(condition=condicao) is False

    def test_estado_desconhecido_nao_fecha(self):
        # o teste e NEGATIVO (nao pode ter defeito), e nao positivo: anuncio
        # honesto que nao escreveu sobre conservacao sai `unknown`.
        assert self._abre(condition="unknown") is True

    def test_o_watch_corroborado_de_verdade_alcanca_a_curva(self):
        """Fim a fim pela derivacao, sem evidencia montada na mao."""
        from app.ai.extract import derive

        listing = Listing(id="w1", title="Apple Watch Ultra 2 49mm titanio",
                          description="reloj apple watch ultra 2, impecable",
                          price=380.0, shipping=True, attrs="{}")
        analysis = Analysis(listing_id="w1", trigger="new", is_product=True,
                            profile_key="watch",
                            extracted=json.dumps({
                                "is_target": True, "linha": "ultra",
                                "geracao": 2, "caixa_mm": 49,
                                "condition": "bom", "confidence": 1.0}))
        derive(listing, analysis, get_profile("watch"))
        assert json.loads(analysis.extracted)["evidence"]["geracao"] == "text"
        assert _strong_evidence(listing, analysis) is True


# --- ajustes -----------------------------------------------------------------

class TestAjustes:
    """Cada desconto de ponto, isolado. Confianca 1,0 para o multiplicador
    valer exatamente 1 e o delta aparecer limpo na nota."""

    # 20% de desconto: interpolacao entre (0.18, 82) e (0.28, 90) = 83,6
    _BASE = 84

    def test_a_base_e_a_curva_pura(self):
        assert _pontuar(320.0, 400.0).score == self._BASE

    def test_referencia_ampla_desconta_8(self):
        assert _pontuar(320.0, 400.0, ref_kind="fallback").score == self._BASE - 8

    def test_spec_assumida_desconta_4(self):
        assert _pontuar(320.0, 400.0,
                        extracted={"assumed": ["armazenamento"]}).score == self._BASE - 4

    def test_inconsistencia_desconta_12(self):
        assert _pontuar(320.0, 400.0,
                        extracted={"inconsistencies": ["x"]}).score == self._BASE - 12

    def test_defeito_leve_nao_recebe_desconto_arbitrario_de_pontos(self):
        # O custo concreto ja reduziu ref_price em compute_reference.
        assert _pontuar(320.0, 400.0,
                        condition="defeito_leve").score == self._BASE

    def test_regular_e_julgado_contra_a_propria_condicao(self):
        assert _pontuar(320.0, 400.0, condition="regular").score == self._BASE

    def test_o_menu_de_estado_nao_compra_nota(self):
        # o bonus de novo/excelente morreu: um clique que ninguem confere nao
        # vale ponto nenhum.
        base = _pontuar(320.0, 400.0, condition="unknown").score
        for clicado in ("novo", "excelente", "bom"):
            assert _pontuar(320.0, 400.0, condition=clicado).score == base

    def test_custo_do_defeito_nao_e_cobrado_duas_vezes_no_score(self):
        assert _pontuar(320.0, 400.0,
                        extracted={"flags": ["pantalla_rota"]}).score == self._BASE

    def test_confianca_escala_a_nota(self):
        # 0,6 + 0,4 * 0,4 = 0,76 sobre a curva pura (83,6)
        assert _pontuar(320.0, 400.0, confidence=0.4).score == 64
        assert _pontuar(320.0, 400.0, confidence=0.4).score < self._BASE

    def test_confianca_ausente_vale_meia(self):
        assert _pontuar(320.0, 400.0, confidence=None).score == round(83.6 * 0.8)

    def test_a_nota_nunca_sai_de_0_a_100(self):
        # 15% ACIMA da mediana (curva no 18) com todos os descontos: -21 bruto,
        # e nota negativa nao existe.
        caro = _pontuar(460.0, 400.0, condition="defeito_leve",
                        extracted={"inconsistencies": ["a"], "assumed": ["b"]},
                        ref_kind="fallback")
        assert caro.discount_pct == -0.15
        assert caro.score == 0


class TestCondicaoMortaNaoDependeDeReferencia:
    """"pecas"/"defeito grave" e veredito sobre o APARELHO, nao sobre o preco."""

    def test_pecas_sem_referencia_pontua_zero(self):
        assert _pontuar(100.0, None, condition="pecas").score == 0

    def test_defeito_grave_sem_referencia_pontua_zero(self):
        assert _pontuar(100.0, None, condition="defeito_grave").score == 0

    def test_pecas_com_referencia_continua_zero(self):
        assert _pontuar(100.0, 400.0, condition="pecas").score == 0

    def test_sem_referencia_nao_ha_nota(self):
        analysis = _pontuar(320.0, None)
        assert analysis.score is None and analysis.discount_pct is None

    def test_sem_preco_nao_ha_nota(self):
        assert _pontuar(None, 400.0).score is None


# --- a etapa inteira ---------------------------------------------------------

class TestScoreAnalysis:
    _VARIANT = "iphone_13_pro_128"

    def test_fim_a_fim_pontua_e_carimba_a_versao(self, sf, cfg):
        with sf() as s:
            busca = make_search(s)
            listing = make_listing(s, busca, price=320.0)
            analysis = _analise(s, listing, variant_key=self._VARIANT,
                                confidence=1.0)
            for i, preco in enumerate([380.0, 400.0, 400.0, 420.0, 400.0]):
                _comparavel(s, busca, price=preco, dias=i,
                            variant_key=self._VARIANT)
            score_analysis(s, cfg, listing, analysis)
            s.commit()
        assert analysis.ref_kind == "exact"
        assert analysis.ref_price == 400.0
        assert analysis.discount_pct == 0.2
        assert analysis.score == 84
        assert analysis.score_version == SCORE_VERSION
        assert analysis.scored_at is not None

    def test_nao_produto_sai_da_fila_com_a_versao_carimbada(self, sf, cfg):
        # sem a versao aqui, a repontuacao re-seleciona os nao-produtos a cada
        # ciclo, para sempre: eles nunca alcancam a versao.
        with sf() as s:
            busca = make_search(s)
            listing = make_listing(s, busca)
            analysis = _analise(s, listing, is_product=False)
            score_analysis(s, cfg, listing, analysis)
            s.commit()
        assert analysis.score is None
        assert analysis.status == "skipped"
        assert analysis.score_version == SCORE_VERSION

    def test_sem_nenhuma_das_duas_chaves_nao_ha_com_o_que_comparar(self, sf, cfg):
        with sf() as s:
            busca = make_search(s)
            listing = make_listing(s, busca)
            analysis = _analise(s, listing, variant_key=None, fallback_key=None)
            score_analysis(s, cfg, listing, analysis)
            s.commit()
        assert analysis.ref_kind == "ambiguous"
        assert analysis.score is None
        assert analysis.ref_price is None

    def test_a_chave_grossa_sozinha_ainda_pontua(self, sf, cfg):
        """Estado NORMAL do generico: o vendedor nao declara a configuracao.

        Exigir a chave fina calaria para sempre todo produto cuja variante quase
        nunca e declarada (Ray-Ban Meta, Apple Watch, PS5).
        """
        with sf() as s:
            busca = make_search(s)
            listing = make_listing(s, busca, price=320.0)
            analysis = _analise(s, listing, variant_key=None,
                                fallback_key="iphone_13_pro", confidence=1.0)
            for i in range(5):
                _comparavel(s, busca, price=400.0, dias=i,
                            fallback_key="iphone_13_pro")
            score_analysis(s, cfg, listing, analysis)
            s.commit()
        assert analysis.ref_kind == "fallback"
        assert analysis.score == 84 - 8

    def test_variante_ambigua_do_perfil_fica_sem_nota(self, sf, cfg, monkeypatch):
        ambiguo = replace(get_profile("iphone"),
                          is_ambiguous=lambda vk: vk == self._VARIANT)
        monkeypatch.setattr("app.ai.score.get_profile", lambda _k: ambiguo)
        with sf() as s:
            busca = make_search(s)
            listing = make_listing(s, busca, price=320.0)
            analysis = _analise(s, listing, variant_key=self._VARIANT)
            for i in range(5):
                _comparavel(s, busca, price=400.0, dias=i,
                            variant_key=self._VARIANT)
            score_analysis(s, cfg, listing, analysis)
            s.commit()
        assert analysis.ref_kind == "ambiguous"
        assert analysis.score is None


class TestRescore:
    def test_repontua_sem_gastar_ia_e_derruba_o_selo(self, sf, cfg):
        """A regua nova vale para o acervo, de graca, e o selo premium cai
        junto quando o retrato que o juiz leu deixa de valer."""
        with sf() as s:
            busca = make_search(s, profile_key="iphone")
            listing = make_listing(s, busca, title="iPhone 13 Pro 256GB",
                                   description="iphone 13 pro 256gb impecable",
                                   price=320.0)
            analysis = _analise(
                s, listing, variant_key="iphone_13_pro_128", confidence=1.0,
                extracted={"is_target": True, "model": "iPhone 13 Pro",
                           "storage_gb": 256, "condition": "bom",
                           "confidence": 1.0})
            analysis.deal_confirmed = True
            analysis.confirm_model = "gemini-3.6-flash"
            analysis.confirmed_at = utcnow()
            analysis.confirm_count = 1
            for i in range(5):
                _comparavel(s, busca, price=400.0, dias=i,
                            variant_key="iphone_13_pro_256")
            rescore(s, cfg, listing, analysis)
            s.commit()
        # a derivacao corrigiu a chave, e so entao a mediana existiu
        assert analysis.variant_key == "iphone_13_pro_256"
        assert analysis.ref_kind == "exact"
        assert analysis.score == 84
        # o juiz aprovou outro aparelho: o selo cai, o contador nao
        assert analysis.deal_confirmed is None
        assert analysis.confirmed_at is None
        assert analysis.confirm_count == 1

    def test_retrato_intacto_preserva_o_selo(self, sf, cfg):
        with sf() as s:
            busca = make_search(s, profile_key="iphone")
            listing = make_listing(s, busca, title="iPhone 13 Pro 256GB",
                                   description="iphone 13 pro 256gb impecable",
                                   price=320.0)
            analysis = _analise(
                s, listing, variant_key="iphone_13_pro_256",
                fallback_key="iphone_13_pro", confidence=1.0,
                extracted={"is_target": True, "model": "iPhone 13 Pro",
                           "storage_gb": 256, "condition": "bom",
                           "confidence": 1.0})
            analysis.deal_confirmed = True
            analysis.confirmed_at = utcnow()
            rescore(s, cfg, listing, analysis)
            s.commit()
        assert analysis.variant_key == "iphone_13_pro_256"
        assert analysis.deal_confirmed is True


# --- plano de consulta da regua -----------------------------------------------

def _planos_das_consultas(sf, executar) -> list[str]:
    """Roda `executar(session)` e devolve o EXPLAIN QUERY PLAN de cada SELECT
    que ele disparou contra `analyses`."""
    from sqlalchemy import event

    capturadas: list[tuple[str, object]] = []

    def _captura(_conn, _cursor, statement, parameters, _context, _many):
        if statement.lstrip().upper().startswith("SELECT") and "analyses" in statement:
            capturadas.append((statement, parameters))

    with sf() as s:
        engine = s.get_bind()
        event.listen(engine, "before_cursor_execute", _captura)
        try:
            executar(s)
        finally:
            event.remove(engine, "before_cursor_execute", _captura)
        cur = s.connection().connection.cursor()
        planos = []
        for statement, parameters in capturadas:
            linhas = cur.execute("EXPLAIN QUERY PLAN " + statement,
                                 parameters).fetchall()
            planos.append("\n".join(linha[-1] for linha in linhas))
        cur.close()
    return planos


def test_regua_nunca_varre_analyses_inteira(sf, cfg):
    """Regressao do ciclo de reinicios de 11/2026 na VPS.

    `_ULTIMA_ANALISE` procura a ultima analise de cada comparavel por
    `listing_id`. Sem indice nessa coluna o SQLite le a tabela inteira por
    comparavel: com 138 mil analises, 45 s por consulta, e o watchdog matava o
    processo a cada ~11 min. Toda leitura de `analyses` da regua tem de usar
    indice.
    """
    with sf() as s:
        busca = make_search(s)
        listing = make_listing(s, busca)
        _analise(s, listing, variant_key="iphone_13_128",
                 fallback_key="iphone_13")
        s.commit()

    def _executar(s):
        reference_prices(s, cfg, "iphone_13_128", Analysis.variant_key,
                         "outro", "iphone", ("bom",))
        is_covered(s, cfg, "iphone", "iphone_13_128", Analysis.variant_key)
        is_covered(s, cfg, "iphone", "iphone_13", Analysis.fallback_key)

    planos = _planos_das_consultas(sf, _executar)
    assert len(planos) == 3
    for plano in planos:
        for linha in plano.splitlines():
            if linha.startswith(("SCAN", "SEARCH")) and "analyses" in linha:
                assert "USING" in linha, plano
