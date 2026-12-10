"""Score curves, strong evidence, adjustments and re-scoring.

Runs against real SQLite.
"""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import timedelta

import pytest

from app.ai.score import (
    SCORE_VERSION,
    _bell,
    _strong_evidence,
    compute_pre_score,
    rescore,
    score_analysis,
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

    @pytest.mark.parametrize(
        "envio",
        [
            # A missing field is not a promise of shipping, which is what protects
            # against payment scams.
            None,
            False,
        ],
        ids=["envio-desconhecido-nao-abre", "sem-envio-nao-abre"],
    )
    def test_sem_envio_confirmado_a_curva_paciente_nao_abre(self, envio):
        assert self._abre(shipping=envio) is False

    def test_evidencia_so_no_campo_estruturado_nao_abre(self):
        assert self._abre(extracted={"evidence": {"model": "props"}}) is False

    def test_variante_do_generico_nunca_alcanca_a_curva_paciente(self):
        # A profile with no catalog does not earn tolerance for large discounts.
        assert self._abre(extracted={"evidence": {"variante": "text"}}) is False

    def test_geracao_ecoada_abre_para_o_watch(self):
        assert self._abre(extracted={"evidence": {"geracao": "text"}}) is True

    def test_defeito_declarado_impede_a_evidencia_forte(self):
        assert self._abre(extracted={"defects": ["pantalla rota"]}) is False

    def test_inconsistencia_impede_a_evidencia_forte(self):
        assert self._abre(extracted={"inconsistencies": ["titulo x campo"]}) is False

    def test_confianca_abaixo_de_070_impede_a_evidencia_forte(self):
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

    @pytest.mark.parametrize(
        "campo, valor, desconto",
        [
            ("assumed", "armazenamento", 4),
            ("inconsistencies", "x", 12),
        ],
        ids=["spec-assumida-desconta-4", "inconsistencia-desconta-12"],
    )
    def test_duvida_no_anuncio_desconta_pontos(self, campo, valor, desconto):
        assert _pontuar(320.0, 400.0, extracted={campo: [valor]}).score == self._BASE - desconto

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

    @pytest.mark.parametrize(
        "referencia, condicao",
        [
            (None, "pecas"),
            (None, "defeito_grave"),
            (400.0, "pecas"),
        ],
        ids=[
            "pecas-sem-referencia-pontua-zero",
            "defeito-grave-sem-referencia-pontua-zero",
            "pecas-com-referencia-continua-zero",
        ],
    )
    def test_condicao_morta_pontua_zero_com_ou_sem_referencia(self, referencia, condicao):
        assert _pontuar(100.0, referencia, condition=condicao).score == 0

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
