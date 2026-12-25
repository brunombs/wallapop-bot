"""Price reference: trimmed median, fallback and evidence-based score curves.

Runs against real SQLite.
"""

from __future__ import annotations

import json

import pytest

from app.ai.score import (
    COVERAGE_MIN_ADS,
    compute_reference,
    is_covered,
    reference_prices,
    trimmed_median,
)
from app.models import Analysis
from tests.factories import make_listing, make_search
from tests.test_score import _analise, _comparavel


class TestTrimmedMedian:
    def test_tres_precos_dao_o_valor_do_meio(self):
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

    @pytest.mark.parametrize(
        "dias_dentro, dias_fora",
        [
            (5, 91),
            (89, 90),
        ],
        ids=["fora-da-janela-de-90-dias-nao-conta", "o-dia-90-exato-ja-esta-fora"],
    )
    def test_comparavel_fora_da_janela_de_90_dias_nao_conta(self, sf, cfg, dias_dentro, dias_fora):
        with sf() as s:
            busca = make_search(s)
            _comparavel(s, busca, price=300.0, dias=dias_dentro, variant_key=self._KEY)
            _comparavel(s, busca, price=999.0, dias=dias_fora, variant_key=self._KEY)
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
            lixo = _comparavel(s, busca, price=150.0, variant_key=self._KEY)
            lixo.lixo = "tela com problema"
            s.flush()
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

    def test_vale_a_analise_mais_nova_do_anuncio(self, sf, cfg):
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

    @pytest.mark.parametrize(
        "dias_a, dias_b, coberta",
        [
            (5, 10, True),
            (40, 60, False),
            (3, 3, False),
        ],
        ids=[
            "dois-dias-distintos-nos-ultimos-30-e-coberta",
            "dois-dias-fora-dos-30-mas-dentro-dos-90-nao-e-coberta",
            "dois-anuncios-no-MESMO-dia-nao-bastam",
        ],
    )
    def test_cobertura_exige_dois_dias_distintos_nos_ultimos_30(
        self, sf, cfg, dias_a, dias_b, coberta
    ):
        with sf() as s:
            busca = make_search(s)
            _comparavel(s, busca, price=300.0, dias=dias_a, variant_key=self._KEY)
            _comparavel(s, busca, price=310.0, dias=dias_b, variant_key=self._KEY)
            assert self._chamar(s, cfg) is coberta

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
        is_covered(s, cfg, "iphone", "iphone_13_128", Analysis.variant_key, 1)
        is_covered(s, cfg, "iphone", "iphone_13", Analysis.fallback_key, 1)

    planos = _planos_das_consultas(sf, _executar)
    assert len(planos) == 5
    for plano in planos:
        for linha in plano.splitlines():
            if linha.startswith(("SCAN", "SEARCH")) and "analyses" in linha:
                assert "USING" in linha, plano
