"""Price reference: trimmed median, fallback and evidence-based score curves.

Runs against real SQLite.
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


def _analise(
    session,
    listing,
    *,
    profile_key="iphone",
    variant_key=None,
    fallback_key=None,
    condition="bom",
    confidence=0.9,
    is_product=True,
    extracted=None,
    status="done",
) -> Analysis:
    analysis = Analysis(
        listing_id=listing.id,
        trigger="new",
        status=status,
        profile_key=profile_key,
        is_product=is_product,
        variant_key=variant_key,
        fallback_key=fallback_key,
        condition=condition,
        confidence=confidence,
        extracted=json.dumps(extracted or {}),
    )
    session.add(analysis)
    session.flush()
    return analysis


def _comparavel(
    session,
    search,
    *,
    price,
    dias=5,
    profile_key="iphone",
    variant_key=None,
    fallback_key=None,
    condition="bom",
    is_product=True,
    discarded=False,
) -> Listing:
    """An analyzed listing, candidate for the median."""
    quando = utcnow() - timedelta(days=dias)
    listing = make_listing(
        session, search, price=price, first_seen_at=quando, last_seen_at=quando, discarded=discarded
    )
    _analise(
        session,
        listing,
        profile_key=profile_key,
        variant_key=variant_key,
        fallback_key=fallback_key,
        condition=condition,
        is_product=is_product,
    )
    return listing


def _pontuar(
    price,
    ref,
    *,
    condition="bom",
    confidence=1.0,
    ref_kind="exact",
    extracted=None,
    shipping=False,
    profile_key="iphone",
) -> Analysis:
    """A transient (listing, analysis) pair, just to exercise the curve."""
    listing = Listing(id="alvo", title="t", price=price, shipping=shipping)
    analysis = Analysis(
        listing_id="alvo",
        trigger="new",
        profile_key=profile_key,
        is_product=True,
        condition=condition,
        confidence=confidence,
        ref_price=ref,
        ref_count=10,
        ref_kind=ref_kind,
        extracted=json.dumps(extracted or {}),
    )
    compute_pre_score(analysis, listing)
    return analysis


class TestTrimmedMedian:
    def test_mediana_simples(self):
        assert trimmed_median([100.0, 200.0, 300.0]) == 200.0

    def test_apara_dez_por_cento_de_cada_ponta(self):
        # 1 EUR (scam) and 100000 are trimmed: n=10, k=1
        precos = [1.0, 400.0, 420.0, 440.0, 460.0, 480.0, 500.0, 520.0, 540.0, 100000.0]
        assert trimmed_median(precos) == 470.0

    def test_lista_curta_cai_para_a_mediana_simples(self):
        # n=5 means k=0: nothing is trimmed
        assert trimmed_median([260.0, 280.0, 300.0, 320.0, 340.0]) == 300.0
        assert trimmed_median([200.0, 300.0]) == 250.0
        assert trimmed_median([200.0]) == 200.0

    def test_lista_vazia_nao_inventa_referencia(self):
        assert trimmed_median([]) is None


class TestReferencePrices:
    """Each filter on its own: a control comparable next to the violating one."""

    _KEY = "iphone_13_pro_128"

    def _chamar(self, session, excluir="nenhum", profile_key="iphone", cfg=None):
        return reference_prices(
            session, cfg, self._KEY, Analysis.variant_key, excluir, profile_key, "bom"
        )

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
        # iPhone floor of 100 EUR, strict: 99 EUR is a placeholder price.
        with sf() as s:
            busca = make_search(s)
            _comparavel(s, busca, price=300.0, variant_key=self._KEY)
            _comparavel(s, busca, price=99.0, variant_key=self._KEY)
            _comparavel(s, busca, price=100.0, variant_key=self._KEY)
            assert self._chamar(s, cfg=cfg) == [300.0]

    def test_perfil_barato_baixa_o_piso(self, sf, cfg):
        # The generic profile sells 30 EUR products, so it needs a lower floor.
        with sf() as s:
            busca = make_search(s, profile_key="generico")
            _comparavel(s, busca, price=30.0, profile_key="generico", variant_key=self._KEY)
            _comparavel(s, busca, price=1.0, profile_key="generico", variant_key=self._KEY)
            assert self._chamar(s, profile_key="generico", cfg=cfg) == [30.0]
            assert self._chamar(s, cfg=cfg) == []  # same listing, iPhone floor

    @pytest.mark.parametrize("condicao", ["pecas", "defeito_grave"])
    def test_condicao_excluida_nao_vira_regua(self, sf, cfg, condicao):
        with sf() as s:
            busca = make_search(s)
            _comparavel(s, busca, price=300.0, variant_key=self._KEY)
            _comparavel(s, busca, price=999.0, variant_key=self._KEY, condition=condicao)
            assert self._chamar(s, cfg=cfg) == [300.0]

    def test_descartado_e_nao_produto_ficam_fora(self, sf, cfg):
        with sf() as s:
            busca = make_search(s)
            _comparavel(s, busca, price=300.0, variant_key=self._KEY)
            _comparavel(s, busca, price=999.0, variant_key=self._KEY, discarded=True)
            _comparavel(s, busca, price=888.0, variant_key=self._KEY, is_product=False)
            assert self._chamar(s, cfg=cfg) == [300.0]

    def test_outro_perfil_nao_conta(self, sf, cfg):
        with sf() as s:
            busca = make_search(s)
            _comparavel(s, busca, price=300.0, variant_key=self._KEY)
            _comparavel(s, busca, price=999.0, variant_key=self._KEY, profile_key="ipad")
            assert self._chamar(s, cfg=cfg) == [300.0]

    def test_o_proprio_anuncio_nao_se_compara_consigo(self, sf, cfg):
        with sf() as s:
            busca = make_search(s)
            _comparavel(s, busca, price=300.0, variant_key=self._KEY)
            eu = _comparavel(s, busca, price=999.0, variant_key=self._KEY)
            assert self._chamar(s, excluir=eu.id, cfg=cfg) == [300.0]

    def test_a_busca_de_origem_nao_fatia_a_amostra(self, sf, cfg):
        """The reference is global per profile, so overlapping searches add up."""
        with sf() as s:
            uma = make_search(s, name="busca A")
            outra = make_search(s, name="busca B")
            _comparavel(s, uma, price=300.0, variant_key=self._KEY)
            _comparavel(s, outra, price=400.0, variant_key=self._KEY)
            assert sorted(self._chamar(s, cfg=cfg)) == [300.0, 400.0]

    def test_duas_analises_do_mesmo_anuncio_contam_uma_vez(self, sf, cfg):
        """A listing with several analyses counts once in the sample."""
        with sf() as s:
            busca = make_search(s)
            caro = _comparavel(s, busca, price=900.0, variant_key=self._KEY)
            _analise(s, caro, variant_key=self._KEY)  # the analysis from the price drop
            _comparavel(s, busca, price=300.0, variant_key=self._KEY)
            assert sorted(self._chamar(s, cfg=cfg)) == [300.0, 900.0]

    def test_a_analise_pendente_da_queda_nao_apaga_o_anuncio(self, sf, cfg):
        """A pending analysis without a verdict must not hide the listing."""
        with sf() as s:
            busca = make_search(s)
            caiu = _comparavel(s, busca, price=300.0, variant_key=self._KEY)
            _analise(s, caiu, is_product=None, variant_key=None, condition=None, status="pending")
            assert self._chamar(s, cfg=cfg) == [300.0]

    def test_vale_a_analise_mais_NOVA_do_anuncio(self, sf, cfg):
        # Re-extraction fixed 128GB to 256GB: it belongs only to the 256 median.
        with sf() as s:
            busca = make_search(s)
            corrigido = _comparavel(s, busca, price=500.0, variant_key=self._KEY)
            _analise(s, corrigido, variant_key="iphone_13_pro_256")
            assert self._chamar(s, cfg=cfg) == []
            assert reference_prices(
                s, cfg, "iphone_13_pro_256", Analysis.variant_key, "nenhum", "iphone", "bom"
            ) == [500.0]


class TestIsCovered:
    """Coverage means a recent flow, not a few listings spread over months."""

    _KEY = "iphone_13_pro_128"

    def _chamar(self, session, cfg):
        return is_covered(session, cfg, "iphone", self._KEY, Analysis.variant_key)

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
        # A baseline brings hundreds of listings in one day, so volume also counts.
        with sf() as s:
            busca = make_search(s)
            for _ in range(COVERAGE_MIN_ADS):
                _comparavel(s, busca, price=300.0, dias=40, variant_key=self._KEY)
            assert self._chamar(s, cfg) is True

    def test_condicao_ruim_ainda_e_fluxo(self, sf, cfg):
        # Coverage belongs to the variant: bad listings still make a flow.
        with sf() as s:
            busca = make_search(s)
            _comparavel(s, busca, price=1.0, dias=5, variant_key=self._KEY, condition="pecas")
            _comparavel(s, busca, price=1.0, dias=10, variant_key=self._KEY, condition="pecas")
            assert self._chamar(s, cfg) is True


class TestComputeReference:
    _VARIANT = "iphone_13_pro_128"
    _FALLBACK = "iphone_13_pro"

    def _alvo(self, session, busca, *, price=250.0, variant=None, fallback=None):
        listing = make_listing(session, busca, price=price)
        analysis = _analise(session, listing, variant_key=variant, fallback_key=fallback)
        return listing, analysis

    def test_cinco_na_chave_fina_dao_mediana_exata(self, sf, cfg):
        with sf() as s:
            busca = make_search(s)
            listing, analysis = self._alvo(s, busca, variant=self._VARIANT, fallback=self._FALLBACK)
            for i, preco in enumerate([280.0, 300.0, 260.0, 320.0, 340.0]):
                _comparavel(
                    s,
                    busca,
                    price=preco,
                    dias=5 + i,
                    variant_key=self._VARIANT,
                    fallback_key=self._FALLBACK,
                )
            compute_reference(s, cfg, listing, analysis)
        assert analysis.ref_kind == "exact"
        assert analysis.ref_price == 300.0
        assert analysis.ref_count == 5

    def test_a_chave_fina_magra_nao_cai_para_a_grossa(self, sf, cfg):
        with sf() as s:
            busca = make_search(s)
            listing, analysis = self._alvo(s, busca, variant=self._VARIANT, fallback=self._FALLBACK)
            _comparavel(s, busca, price=200.0, dias=3, variant_key=self._VARIANT)
            _comparavel(s, busca, price=210.0, dias=10, variant_key=self._VARIANT)
            for i, preco in enumerate([150.0, 160.0, 170.0, 180.0, 190.0]):
                _comparavel(s, busca, price=preco, dias=4 + i, fallback_key=self._FALLBACK)
            compute_reference(s, cfg, listing, analysis)
        assert analysis.ref_kind == "none"
        assert analysis.ref_price is None
        assert analysis.ref_count == 2

    def test_sem_amostra_mas_com_fluxo_espera(self, sf, cfg):
        with sf() as s:
            busca = make_search(s)
            listing, analysis = self._alvo(s, busca, variant=self._VARIANT, fallback=self._FALLBACK)
            _comparavel(s, busca, price=190.0, dias=3, variant_key=self._VARIANT)
            _comparavel(s, busca, price=195.0, dias=10, variant_key=self._VARIANT)
            for i, preco in enumerate([170.0, 175.0, 180.0]):
                _comparavel(s, busca, price=preco, dias=4 + i, fallback_key=self._FALLBACK)
            compute_reference(s, cfg, listing, analysis)
        assert analysis.ref_kind == "none"
        assert analysis.ref_price is None
        # with a fine key, the coarse one is not comparable
        assert analysis.ref_count == 2

    def test_sem_amostra_e_sem_fluxo_e_carona(self, sf, cfg):
        with sf() as s:
            busca = make_search(s)
            listing, analysis = self._alvo(
                s, busca, variant="iphone_15_pro_max_1024", fallback="iphone_15_pro_max"
            )
            compute_reference(s, cfg, listing, analysis)
        assert analysis.ref_kind == "carona"
        assert analysis.ref_price is None
        assert analysis.ref_count == 0

    def test_amostra_pronta_vence_a_cobertura(self, sf, cfg):
        """Enough comparables win over coverage, so a new search is not born silent."""
        with sf() as s:
            busca = make_search(s)
            listing, analysis = self._alvo(s, busca, variant=self._VARIANT)
            for preco in (280.0, 300.0, 260.0, 320.0, 340.0):
                _comparavel(s, busca, price=preco, dias=0, variant_key=self._VARIANT)
            compute_reference(s, cfg, listing, analysis)
        assert analysis.ref_kind == "exact"
        assert analysis.ref_price == 300.0

    def test_exatamente_cinco_ja_e_amostra(self, sf, cfg):
        """The `ref_min_samples` edge: 4 wait, 5 score."""
        with sf() as s:
            busca = make_search(s)
            listing, analysis = self._alvo(s, busca, variant=self._VARIANT)
            for i in range(4):
                _comparavel(s, busca, price=300.0, dias=i, variant_key=self._VARIANT)
            compute_reference(s, cfg, listing, analysis)
            assert (analysis.ref_kind, analysis.ref_count) == ("none", 4)
            _comparavel(s, busca, price=300.0, dias=9, variant_key=self._VARIANT)
            compute_reference(s, cfg, listing, analysis)
        assert (analysis.ref_kind, analysis.ref_count) == ("exact", 5)

    def test_variante_exata_magra_nao_mistura_capacidades_no_fallback(self, sf, cfg):
        """128 GB with no sample must not inherit the 256/512 GB median."""
        with sf() as s:
            busca = make_search(s)
            listing, analysis = self._alvo(s, busca, variant=self._VARIANT, fallback=self._FALLBACK)
            for i, preco in enumerate((380.0, 390.0, 400.0, 410.0)):
                _comparavel(
                    s,
                    busca,
                    price=preco,
                    dias=1 + i,
                    variant_key=self._VARIANT,
                    fallback_key=self._FALLBACK,
                )
            for i, preco in enumerate((700.0, 720.0, 740.0, 760.0, 780.0)):
                _comparavel(
                    s,
                    busca,
                    price=preco,
                    dias=10 + i,
                    variant_key="iphone_13_pro_512",
                    fallback_key=self._FALLBACK,
                )

            compute_reference(s, cfg, listing, analysis)

        assert analysis.ref_kind == "none"
        assert analysis.ref_price is None
        assert analysis.ref_count == 4

    def test_condicao_saudavel_usa_o_conjunto_saudavel_inteiro(self, sf, cfg):
        """Healthy conditions share one sample instead of one bucket each.

        Per-class buckets would leave sellers who declare a condition with the smallest
        sample. Defect classes stay separate.
        """
        with sf() as s:
            busca = make_search(s)
            listing, analysis = self._alvo(s, busca, variant=self._VARIANT)
            analysis.condition = "excelente"
            for i, preco in enumerate((410.0, 420.0, 430.0, 440.0)):
                _comparavel(
                    s,
                    busca,
                    price=preco,
                    dias=1 + i,
                    variant_key=self._VARIANT,
                    condition="excelente",
                )
            for preco in (300.0, 310.0, 320.0, 330.0, 340.0):
                _comparavel(s, busca, price=preco, variant_key=self._VARIANT, condition="bom")

            compute_reference(s, cfg, listing, analysis)

        # 4 excellent + 5 good = 9 prices, untrimmed, so the median is the 5th
        assert analysis.ref_kind == "exact"
        assert analysis.ref_count == 9
        assert analysis.ref_price == 340.0

    def test_unknown_entra_na_amostra_saudavel(self, sf, cfg):
        """`unknown` means the text said nothing about condition, so it counts."""
        with sf() as s:
            busca = make_search(s)
            listing, analysis = self._alvo(s, busca, variant=self._VARIANT)
            analysis.condition = "excelente"
            for i, preco in enumerate((300.0, 310.0)):
                _comparavel(
                    s,
                    busca,
                    price=preco,
                    dias=1 + i,
                    variant_key=self._VARIANT,
                    condition="excelente",
                )
            for i, preco in enumerate((400.0, 410.0, 420.0)):
                _comparavel(
                    s,
                    busca,
                    price=preco,
                    dias=5 + i,
                    variant_key=self._VARIANT,
                    condition="unknown",
                )

            compute_reference(s, cfg, listing, analysis)

        assert analysis.ref_count == 5
        assert analysis.ref_price == 400.0

    def test_defeito_nao_entra_na_amostra_saudavel(self, sf, cfg):
        """Defective devices must not drag down the healthy median."""
        with sf() as s:
            busca = make_search(s)
            listing, analysis = self._alvo(s, busca, variant=self._VARIANT)
            analysis.condition = "excelente"
            for i, preco in enumerate((410.0, 420.0, 430.0, 440.0)):
                _comparavel(
                    s,
                    busca,
                    price=preco,
                    dias=1 + i,
                    variant_key=self._VARIANT,
                    condition="excelente",
                )
            for preco in (100.0, 110.0, 120.0, 130.0, 140.0):
                _comparavel(s, busca, price=preco, variant_key=self._VARIANT, condition="regular")

            compute_reference(s, cfg, listing, analysis)

        assert analysis.ref_count == 4  # only the 4 excellent
        assert analysis.ref_price is None  # below ref_min_samples

    @pytest.mark.parametrize("condition", [None, "unknown"])
    def test_condicao_desconhecida_usa_apenas_comparaveis_saudaveis(self, sf, cfg, condition):
        """A missing condition does not mix defects into the healthy median."""
        with sf() as s:
            busca = make_search(s)
            listing, analysis = self._alvo(s, busca, variant=self._VARIANT)
            analysis.condition = condition
            for i, (preco, saudavel) in enumerate(
                [
                    (300.0, "bom"),
                    (310.0, "excelente"),
                    (320.0, "novo"),
                    (330.0, "bom"),
                    (340.0, "excelente"),
                ]
            ):
                _comparavel(
                    s, busca, price=preco, dias=i, variant_key=self._VARIANT, condition=saudavel
                )
            for i, ruim in enumerate(("regular", "defeito_leve"), start=10):
                _comparavel(
                    s, busca, price=120.0, dias=i, variant_key=self._VARIANT, condition=ruim
                )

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
                _comparavel(
                    s, busca, price=400.0, dias=i, variant_key=self._VARIANT, condition="bom"
                )

            compute_reference(s, cfg, listing, analysis)

        assert analysis.ref_kind == "none"
        assert analysis.ref_price is None
        assert analysis.ref_count == 5


class TestScore001CasosComerciais:
    """Expected verdicts for commercial cases."""

    _VARIANT = "iphone_13_pro_128"

    def _pontuar_caso(
        self, session, busca, *, price, condition="bom", extracted=None, is_product=True
    ):
        listing = make_listing(session, busca, price=price, shipping=True)
        analysis = _analise(
            session,
            listing,
            variant_key=self._VARIANT,
            fallback_key="iphone_13_pro",
            condition=condition,
            confidence=1.0,
            is_product=is_product,
            extracted=extracted,
        )
        for i in range(5):
            _comparavel(
                session,
                busca,
                price=400.0,
                dias=i,
                variant_key=self._VARIANT,
                fallback_key="iphone_13_pro",
                condition="bom",
            )
        score_analysis(session, cfg=self._cfg, listing=listing, analysis=analysis)
        return analysis

    @pytest.fixture(autouse=True)
    def _recebe_cfg(self, cfg):
        self._cfg = cfg

    def test_1_saudavel_usa_mesma_variante_capacidade_e_condicao(self, sf):
        with sf() as s:
            busca = make_search(s)
            listing = make_listing(s, busca, price=320.0, shipping=True)
            analysis = _analise(
                s,
                listing,
                variant_key=self._VARIANT,
                fallback_key="iphone_13_pro",
                condition="bom",
                confidence=1.0,
            )
            for i in range(5):
                _comparavel(
                    s,
                    busca,
                    price=400.0,
                    dias=i,
                    variant_key=self._VARIANT,
                    fallback_key="iphone_13_pro",
                    condition="bom",
                )
            for i in range(5):
                _comparavel(
                    s,
                    busca,
                    price=180.0,
                    dias=10 + i,
                    variant_key=self._VARIANT,
                    fallback_key="iphone_13_pro",
                    condition="defeito_leve",
                )

            score_analysis(s, self._cfg, listing, analysis)

        assert analysis.ref_kind == "exact"
        assert analysis.ref_price == 400.0
        assert analysis.discount_pct == 0.2
        assert analysis.score == 84

    def test_2_face_id_quebrado_sem_desconto_suficiente_nao_alerta(self, sf):
        with sf() as s:
            analysis = self._pontuar_caso(
                s,
                make_search(s),
                price=280.0,
                condition="defeito_leve",
                extracted={"flags": ["face_id_inoperante"]},
            )
        assert analysis.ref_price == 280.0  # 400 minus an estimated 120 EUR repair
        assert analysis.discount_pct == 0.0
        assert analysis.score < 70

    def test_3_face_id_quebrado_com_desconto_excepcional_alerta_com_nota(self, sf):
        with sf() as s:
            analysis = self._pontuar_caso(
                s,
                make_search(s),
                price=210.0,
                condition="defeito_leve",
                extracted={"flags": ["face_id_inoperante"]},
            )
        assert analysis.ref_price == 280.0
        assert analysis.discount_pct == 0.25
        assert analysis.score >= 70
        assert "face_id_inoperante" in json.loads(analysis.extracted)["flags"]

    def test_4_bateria_degradada_reduz_referencia_antes_da_margem(self, sf):
        with sf() as s:
            analysis = self._pontuar_caso(
                s,
                make_search(s),
                price=256.0,
                condition="defeito_leve",
                extracted={"battery_health_pct": 75},
            )
        assert analysis.ref_price == 320.0  # 400 minus an estimated 80 EUR replacement
        assert analysis.discount_pct == 0.2
        assert analysis.score == 84

    def test_5_tela_trincada_reduz_referencia_antes_da_margem(self, sf):
        with sf() as s:
            analysis = self._pontuar_caso(
                s,
                make_search(s),
                price=224.0,
                condition="defeito_leve",
                extracted={"flags": ["pantalla_rota"]},
            )
        assert analysis.ref_price == 280.0  # 400 minus an estimated 120 EUR replacement
        assert analysis.discount_pct == 0.2
        assert analysis.score == 84

    def test_6_peca_nao_original_reduz_referencia_e_preserva_nota(self, sf):
        with sf() as s:
            analysis = self._pontuar_caso(
                s,
                make_search(s),
                price=256.0,
                condition="defeito_leve",
                extracted={"flags": ["pantalla_cambiada"]},
            )
        assert analysis.ref_price == 320.0  # estimated 80 EUR depreciation
        assert analysis.discount_pct == 0.2
        assert analysis.score == 84
        assert "pantalla_cambiada" in json.loads(analysis.extracted)["flags"]

    @pytest.mark.parametrize("flag", ["icloud_bloqueado", "imei_bloqueado"])
    def test_7_bloqueio_icloud_ou_imei_nunca_alerta(self, sf, flag):
        with sf() as s:
            analysis = self._pontuar_caso(
                s,
                make_search(s),
                price=120.0,
                condition="defeito_grave",
                extracted={"flags": [flag]},
            )
        assert analysis.score == 0

    def test_8_aparelho_que_nao_liga_nunca_alerta(self, sf):
        with sf() as s:
            analysis = self._pontuar_caso(
                s,
                make_search(s),
                price=120.0,
                condition="defeito_grave",
                extracted={"flags": ["no_enciende"]},
            )
        assert analysis.score == 0

    def test_9_replica_nunca_alerta(self, sf):
        with sf() as s:
            analysis = self._pontuar_caso(
                s,
                make_search(s),
                price=120.0,
                is_product=False,
                extracted={"flags": ["replica"]},
            )
        assert analysis.status == "skipped"
        assert analysis.score is None


class TestCurvas:
    """The four points separating opportunity from scam."""

    def test_o_pico_e_o_mesmo_nas_duas_curvas(self):
        # Up to 28% off the curves match: evidence only matters past the peak.
        assert _bell(0.28) == 90.0
        assert _bell(0.28, trusted=True) == 90.0

    def test_42_por_cento_sem_evidencia_forte_cai_para_52(self):
        assert _bell(0.42) == pytest.approx(52.0)

    def test_42_por_cento_com_evidencia_forte_segue_alertando(self):
        # interpolation between (0.28, 90) and (0.45, 80)
        assert _bell(0.42, trusted=True) == pytest.approx(81.7647, abs=0.001)

    def test_80_por_cento_e_suspeito_ate_corroborado(self):
        # scammers also write specs in titles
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
        # 81.76 rounded: confidence 1.0 makes the multiplier 1
        assert paciente.score == 82


class TestStrongEvidence:
    """The large-discount tail only opens for proven specs."""

    def _abre(self, **kw) -> bool:
        dados = {"evidence": {"model": "text"}}
        dados.update(kw.pop("extracted", {}))
        listing = Listing(id="x", title="t", price=100.0, shipping=kw.pop("shipping", True))
        analysis = Analysis(
            listing_id="x",
            trigger="new",
            is_product=True,
            condition=kw.pop("condition", "bom"),
            confidence=kw.pop("confidence", 0.9),
            extracted=json.dumps(dados),
        )
        return _strong_evidence(listing, analysis)

    def test_modelo_ecoado_no_texto_com_envio_abre(self):
        assert self._abre() is True

    def test_envio_desconhecido_nao_abre(self):
        # A missing field is not a promise of shipping, which is what protects
        # against payment scams.
        assert self._abre(shipping=None) is False

    def test_sem_envio_nao_abre(self):
        assert self._abre(shipping=False) is False

    def test_evidencia_so_no_campo_estruturado_nao_abre(self):
        assert self._abre(extracted={"evidence": {"model": "props"}}) is False

    def test_variante_do_generico_nunca_alcanca_a_curva_paciente(self):
        # A profile with no catalog does not earn tolerance for large discounts.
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

    @pytest.mark.parametrize("condicao", ["pecas", "defeito_grave", "defeito_leve"])
    def test_condicao_com_defeito_fecha(self, condicao):
        assert self._abre(condition=condicao) is False

    def test_estado_desconhecido_nao_fecha(self):
        # The check is negative (no defect), so `unknown` qualifies.
        assert self._abre(condition="unknown") is True

    def test_o_watch_corroborado_de_verdade_alcanca_a_curva(self):
        """End to end through derivation, with no hand-built evidence."""
        from app.ai.extract import derive

        listing = Listing(
            id="w1",
            title="Apple Watch Ultra 2 49mm titanio",
            description="reloj apple watch ultra 2, impecable",
            price=380.0,
            shipping=True,
            attrs="{}",
        )
        analysis = Analysis(
            listing_id="w1",
            trigger="new",
            is_product=True,
            profile_key="watch",
            extracted=json.dumps(
                {
                    "is_target": True,
                    "linha": "ultra",
                    "geracao": 2,
                    "caixa_mm": 49,
                    "condition": "bom",
                    "confidence": 1.0,
                }
            ),
        )
        derive(listing, analysis, get_profile("watch"))
        assert json.loads(analysis.extracted)["evidence"]["geracao"] == "text"
        assert _strong_evidence(listing, analysis) is True


class TestAjustes:
    """Each adjustment alone, with confidence 1.0 so the delta shows cleanly."""

    # 20% off: interpolation between (0.18, 82) and (0.28, 90) = 83.6
    _BASE = 84

    def test_a_base_e_a_curva_pura(self):
        assert _pontuar(320.0, 400.0).score == self._BASE

    def test_referencia_ampla_desconta_8(self):
        assert _pontuar(320.0, 400.0, ref_kind="fallback").score == self._BASE - 8

    def test_spec_assumida_desconta_4(self):
        assert (
            _pontuar(320.0, 400.0, extracted={"assumed": ["armazenamento"]}).score == self._BASE - 4
        )

    def test_inconsistencia_desconta_12(self):
        assert _pontuar(320.0, 400.0, extracted={"inconsistencies": ["x"]}).score == self._BASE - 12

    def test_defeito_leve_nao_recebe_desconto_arbitrario_de_pontos(self):
        # the repair cost already lowered ref_price in compute_reference
        assert _pontuar(320.0, 400.0, condition="defeito_leve").score == self._BASE

    def test_regular_e_julgado_contra_a_propria_condicao(self):
        assert _pontuar(320.0, 400.0, condition="regular").score == self._BASE

    def test_o_menu_de_estado_nao_compra_nota(self):
        # a "new" claim nobody can verify earns no bonus
        base = _pontuar(320.0, 400.0, condition="unknown").score
        for clicado in ("novo", "excelente", "bom"):
            assert _pontuar(320.0, 400.0, condition=clicado).score == base

    def test_custo_do_defeito_nao_e_cobrado_duas_vezes_no_score(self):
        assert _pontuar(320.0, 400.0, extracted={"flags": ["pantalla_rota"]}).score == self._BASE

    def test_confianca_escala_a_nota(self):
        # 0.6 + 0.4 * 0.4 = 0.76 over the curve (83.6)
        assert _pontuar(320.0, 400.0, confidence=0.4).score == 64
        assert _pontuar(320.0, 400.0, confidence=0.4).score < self._BASE

    def test_confianca_ausente_vale_meia(self):
        assert _pontuar(320.0, 400.0, confidence=None).score == round(83.6 * 0.8)

    def test_a_nota_nunca_sai_de_0_a_100(self):
        # 15% above the median with every penalty: the score floors at zero.
        caro = _pontuar(
            460.0,
            400.0,
            condition="defeito_leve",
            extracted={"inconsistencies": ["a"], "assumed": ["b"]},
            ref_kind="fallback",
        )
        assert caro.discount_pct == -0.15
        assert caro.score == 0


class TestCondicaoMortaNaoDependeDeReferencia:
    """A "parts" or severe defect verdict is about the device, not the price."""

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


class TestScoreAnalysis:
    _VARIANT = "iphone_13_pro_128"

    def test_fim_a_fim_pontua_e_carimba_a_versao(self, sf, cfg):
        with sf() as s:
            busca = make_search(s)
            listing = make_listing(s, busca, price=320.0)
            analysis = _analise(s, listing, variant_key=self._VARIANT, confidence=1.0)
            for i, preco in enumerate([380.0, 400.0, 400.0, 420.0, 400.0]):
                _comparavel(s, busca, price=preco, dias=i, variant_key=self._VARIANT)
            score_analysis(s, cfg, listing, analysis)
            s.commit()
        assert analysis.ref_kind == "exact"
        assert analysis.ref_price == 400.0
        assert analysis.discount_pct == 0.2
        assert analysis.score == 84
        assert analysis.score_version == SCORE_VERSION
        assert analysis.scored_at is not None

    def test_nao_produto_sai_da_fila_com_a_versao_carimbada(self, sf, cfg):
        # Without the version, rescoring would reselect non-products forever.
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
        """The coarse key alone still scores, since many sellers omit the config."""
        with sf() as s:
            busca = make_search(s)
            listing = make_listing(s, busca, price=320.0)
            analysis = _analise(
                s, listing, variant_key=None, fallback_key="iphone_13_pro", confidence=1.0
            )
            for i in range(5):
                _comparavel(s, busca, price=400.0, dias=i, fallback_key="iphone_13_pro")
            score_analysis(s, cfg, listing, analysis)
            s.commit()
        assert analysis.ref_kind == "fallback"
        assert analysis.score == 84 - 8

    def test_variante_ambigua_do_perfil_fica_sem_nota(self, sf, cfg, monkeypatch):
        ambiguo = replace(get_profile("iphone"), is_ambiguous=lambda vk: vk == self._VARIANT)
        monkeypatch.setattr("app.ai.score.get_profile", lambda _k: ambiguo)
        with sf() as s:
            busca = make_search(s)
            listing = make_listing(s, busca, price=320.0)
            analysis = _analise(s, listing, variant_key=self._VARIANT)
            for i in range(5):
                _comparavel(s, busca, price=400.0, dias=i, variant_key=self._VARIANT)
            score_analysis(s, cfg, listing, analysis)
            s.commit()
        assert analysis.ref_kind == "ambiguous"
        assert analysis.score is None


class TestRescore:
    def test_repontua_sem_gastar_ia(self, sf, cfg):
        """A new scoring rule applies to stored listings without LLM calls."""
        with sf() as s:
            busca = make_search(s, profile_key="iphone")
            listing = make_listing(
                s,
                busca,
                title="iPhone 13 Pro 256GB",
                description="iphone 13 pro 256gb impecable",
                price=320.0,
            )
            analysis = _analise(
                s,
                listing,
                variant_key="iphone_13_pro_128",
                confidence=1.0,
                extracted={
                    "is_target": True,
                    "model": "iPhone 13 Pro",
                    "storage_gb": 256,
                    "condition": "bom",
                    "confidence": 1.0,
                },
            )
            for i in range(5):
                _comparavel(s, busca, price=400.0, dias=i, variant_key="iphone_13_pro_256")
            rescore(s, cfg, listing, analysis)
            s.commit()
        # the median only exists once derivation fixed the key
        assert analysis.variant_key == "iphone_13_pro_256"
        assert analysis.ref_kind == "exact"
        assert analysis.score == 84


def _planos_das_consultas(sf, executar) -> list[str]:
    """Returns EXPLAIN QUERY PLAN for each SELECT on `analyses` run by `executar`."""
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
            linhas = cur.execute("EXPLAIN QUERY PLAN " + statement, parameters).fetchall()
            planos.append("\n".join(linha[-1] for linha in linhas))
        cur.close()
    return planos


def test_regua_nunca_varre_analyses_inteira(sf, cfg):
    """Every reference query on `analyses` must use an index.

    Without one on `listing_id` queries took seconds and the watchdog kept killing
    the process.
    """
    with sf() as s:
        busca = make_search(s)
        listing = make_listing(s, busca)
        _analise(s, listing, variant_key="iphone_13_128", fallback_key="iphone_13")
        s.commit()

    def _executar(s):
        reference_prices(s, cfg, "iphone_13_128", Analysis.variant_key, "outro", "iphone", ("bom",))
        is_covered(s, cfg, "iphone", "iphone_13_128", Analysis.variant_key)
        is_covered(s, cfg, "iphone", "iphone_13", Analysis.fallback_key)

    planos = _planos_das_consultas(sf, _executar)
    assert len(planos) == 3
    for plano in planos:
        for linha in plano.splitlines():
            if linha.startswith(("SCAN", "SEARCH")) and "analyses" in linha:
                assert "USING" in linha, plano
