"""Re-scoring analyses that were waiting for comparables or have an old score version."""

from contextlib import contextmanager
from dataclasses import replace
from datetime import timedelta

import pytest

from app.ai.analyze import (
    process_pending,
    repontuar_pendentes,
)
from app.ai.score import SCORE_VERSION
from app.config import Config
from app.db import utcnow
from app.models import Analysis, Search
from tests.factories import make_comparaveis, make_listing, make_search
from tests.fakes import FakePool, nota_fixa
from tests.test_analyze import PAYLOAD_IPHONE, EnqueueRecorder, _extraido, _pendente

# --- rescorer for listings waiting on comparables ------------------------------


def _em_espera(sf, cfg, price=320.0):
    """A really extracted listing that was born without comparables.

    Goes through the real `process_pending`: the rescorer re-derives keys from
    the stored payload, and a hand-built `Analysis` with empty `extracted` would
    prove nothing.
    """
    with sf() as s:
        search = make_search(s, profile_key="iphone", min_score=70)
        search_id = search.id
        listing = make_listing(s, search, price=price, detail_fetched=True)
        listing_id = listing.id
        s.add(
            Analysis(
                listing_id=listing_id, trigger="new", price_at=listing.price, profile_key="iphone"
            )
        )
        s.commit()
    extraido = _extraido(listing_id, storage_gb=128, confidence=1.0)
    process_pending(sf, FakePool([[extraido]]), cfg, enqueue=EnqueueRecorder())
    return search_id, listing_id


def test_analise_sem_comparaveis_nasce_esperando(sf, cfg):
    """Initial state: no score and the wait counter set."""
    _sid, listing_id = _em_espera(sf, cfg)
    with sf() as s:
        analysis = s.query(Analysis).filter_by(listing_id=listing_id).one()
        assert analysis.status == "done"
        assert analysis.score is None
        assert analysis.ref_kind in ("none", "carona")


def _repontuavel(
    sf, *, scored_at=None, ref_kind="none", version=SCORE_VERSION, score=None, listing_id=None
):
    with sf() as s:
        if listing_id is None:
            search = make_search(s, profile_key="iphone")
            listing_id = make_listing(s, search).id
        analysis = Analysis(
            listing_id=listing_id,
            trigger="new",
            status="done",
            profile_key="iphone",
            is_product=True,
            score=score,
            ref_kind=ref_kind,
            score_version=version,
            scored_at=scored_at,
            extracted=PAYLOAD_IPHONE,
        )
        s.add(analysis)
        s.commit()
        return analysis.id, listing_id


@pytest.mark.parametrize("ref_kind", ["none", "carona"])
@pytest.mark.parametrize(
    "idade,esperado",
    [
        (timedelta(hours=5, minutes=59), 0),
        (timedelta(hours=6), 0),
        (timedelta(hours=6, microseconds=1), 1),
        (timedelta(hours=6, minutes=1), 1),
        (None, 1),
    ],
)
def test_repontuacao_respeita_seis_horas(sf, cfg, ref_kind, idade, esperado, monkeypatch):
    agora = utcnow()
    monkeypatch.setattr("app.ai.analyze.utcnow", lambda: agora)
    analysis_id, _ = _repontuavel(sf, ref_kind=ref_kind, scored_at=agora - idade if idade else None)

    assert repontuar_pendentes(sf, cfg, pontuar=nota_fixa(30)) == esperado

    with sf() as s:
        assert s.get(Analysis, analysis_id).score == (30 if esperado else None)


@pytest.mark.parametrize("score", [None, 30])
def test_repontuacao_versao_nova_nao_espera_cooldown(sf, cfg, score):
    analysis_id, _ = _repontuavel(
        sf, scored_at=utcnow(), ref_kind="ambiguous", version=SCORE_VERSION - 1, score=score
    )

    assert repontuar_pendentes(sf, cfg) == 1
    with sf() as s:
        assert s.get(Analysis, analysis_id).score_version == SCORE_VERSION


def test_repontuacao_versao_nula_trata_analise_legada_como_antiga(sf, cfg):
    """A null score version counts as old, so legacy analyses get rescored."""
    analysis_id, _ = _repontuavel(
        sf, scored_at=utcnow(), ref_kind="ambiguous", version=None, score=30
    )

    assert repontuar_pendentes(sf, cfg, pontuar=nota_fixa(55)) == 1

    with sf() as s:
        analysis = s.get(Analysis, analysis_id)
        assert analysis.score == 55


def test_repontuacao_so_processa_analise_selecionada_do_anuncio(sf, cfg):
    antigo, listing_id = _repontuavel(sf, scored_at=utcnow() - timedelta(days=1))
    recente, _ = _repontuavel(sf, listing_id=listing_id, scored_at=utcnow())

    assert repontuar_pendentes(sf, cfg, limite=1, pontuar=nota_fixa(30)) == 1
    with sf() as s:
        assert s.get(Analysis, antigo).score == 30
        assert s.get(Analysis, recente).score is None


def test_repontuacao_commit_por_analise_antes_da_proxima(sf, cfg):
    ids = [_repontuavel(sf)[0] for _ in range(3)]
    pontuadas = []
    # Open the connections before writing: the opening PRAGMAs can also contend
    # for the lock, and that is not what this test is about.
    with sf() as primeira, sf() as segunda:
        primeira.connection()
        segunda.connection()

    def pontuar(session, config, listing, analysis):
        # Another connection must see the results already committed.
        with sf() as leitura:
            assert [leitura.get(Analysis, i).score for i in pontuadas] == [30] * len(pontuadas)
        analysis.score = 30
        pontuadas.append(analysis.id)

    assert repontuar_pendentes(sf, cfg, pontuar=pontuar) == 3
    assert pontuadas == ids


def test_resolver_enfileira_em_lotes_curtos(sf, cfg):
    from app.ai.analyze import _resolver

    criadas = [_repontuavel(sf) for _ in range(3)]
    ids = [analysis_id for analysis_id, _listing_id in criadas]
    cfg = replace(cfg, ai_batch_size=2)
    with sf() as primeira, sf() as segunda:
        primeira.connection()
        segunda.connection()
    abertas = []
    sessoes_de_envio = []
    pulsos = []

    @contextmanager
    def acompanhada():
        with sf() as session:
            abertas.append(session)
            try:
                yield session
            finally:
                abertas.remove(session)

    def enfileirar(session, listing, analysis, reason, search):
        sessoes_de_envio.append(session)
        # The previous batch is visible before the next one starts.
        if analysis.id == ids[-1]:
            with sf() as leitura:
                assert leitura.get(Analysis, ids[0]).verdict == "enfileirado"
        analysis.verdict = "enfileirado"

    _resolver(
        acompanhada,
        cfg,
        list(reversed(ids)),
        enfileirar,
        nota_fixa(90),
        heartbeat=lambda: pulsos.append(1),
    )

    assert len(pulsos) == 6
    assert len(sessoes_de_envio) == 3
    assert sessoes_de_envio[0] is sessoes_de_envio[1]
    assert sessoes_de_envio[1] is not sessoes_de_envio[2]
    assert not abertas
    with sf() as s:
        assert all(s.get(Analysis, i).verdict == "enfileirado" for i in ids)


def test_repontuacao_acorda_analise_ambigua_quando_a_versao_do_score_sobe(sf):
    """Rescoring wakes up `ambiguous` analyses when the score version goes up.

    An iPhone 12 Pro extracted while the catalog did not know it stayed
    `ambiguous`. It is a comparable for the new target, so rescoring must reach
    it at least once when the score version goes up.
    """
    with sf() as s:
        search = make_search(s, profile_key="iphone")
        listing = make_listing(s, search, price=150.0)
        s.add(
            Analysis(
                listing_id=listing.id,
                trigger="new",
                status="done",
                profile_key="iphone",
                is_product=True,
                score=None,
                ref_kind="ambiguous",
                score_version=SCORE_VERSION - 1,
                extracted=PAYLOAD_IPHONE,
            )
        )
        s.commit()
    assert repontuar_pendentes(sf, Config()) == 1


def test_repontuador_resolve_a_espera_quando_a_base_cresce(sf, cfg):
    """The rescorer ends the wait for comparables once the base grows.

    `compute_reference` promises that notification waits for comparables; without
    a rescorer, the first listings of every new variant would stay unscored.
    """
    search_id, listing_id = _em_espera(sf, cfg)
    with sf() as s:
        make_comparaveis(s, s.get(Search, search_id), [380.0, 400.0, 400.0, 420.0, 400.0])
        s.query(Analysis).filter_by(listing_id=listing_id).one().scored_at = utcnow() - timedelta(
            hours=6, minutes=1
        )
        s.commit()

    recorder = EnqueueRecorder()
    assert repontuar_pendentes(sf, cfg, enqueue=recorder) == 1

    with sf() as s:
        analysis = s.query(Analysis).filter_by(listing_id=listing_id).one()
        assert analysis.ref_kind == "exact"
        assert analysis.ref_price == 400.0
        assert analysis.score == 84  # median 400, listing at 320: 20% off
    assert [(c["listing"], c["score"]) for c in recorder.calls] == [(listing_id, 84)]


def test_repontuador_nao_toca_em_quem_ja_tem_nota(sf, cfg):
    """The rescorer only handles the wait: null `score` with ref_kind none or
    carona. Already judged listings do not go back to the queue."""
    _sid, listing_id = _pendente(sf)
    process_pending(
        sf,
        FakePool([[_extraido(listing_id)]]),
        cfg,
        enqueue=EnqueueRecorder(),
        pontuar=nota_fixa(90),
    )
    recorder = EnqueueRecorder()
    assert repontuar_pendentes(sf, cfg, enqueue=recorder) == 0
    assert recorder.calls == []


def test_repontuador_tem_teto_por_ciclo_e_comeca_pelos_mais_antigos(sf, cfg):
    """A per-cycle cap keeps the rescorer from sweeping everything in a 5 s
    loop; oldest first, and since `scored_at` is rewritten on each pass, the
    rotation covers the whole backlog."""
    with sf() as s:
        search = make_search(s, profile_key="iphone", min_score=70)
        for i in range(4):
            listing = make_listing(s, search, price=300.0 + i)
            s.add(
                Analysis(
                    listing_id=listing.id,
                    trigger="new",
                    status="done",
                    profile_key="iphone",
                    is_product=True,
                    score=None,
                    ref_kind="none",
                    extracted=PAYLOAD_IPHONE,
                    variant_key="iphone_13_pro_128",
                    confidence=0.9,
                    scored_at=utcnow() - timedelta(days=10 - i),
                )
            )
        s.commit()
    with sf() as s:
        antigos = {a.listing_id for a in s.query(Analysis).order_by(Analysis.scored_at).limit(2)}

    assert repontuar_pendentes(sf, cfg, limite=2, enqueue=EnqueueRecorder()) == 2

    with sf() as s:
        # the two oldest were rescored, so now they carry the two newest
        # stamps: the rotation covers the whole backlog
        novos = {
            a.listing_id for a in s.query(Analysis).order_by(Analysis.scored_at.desc()).limit(2)
        }
        assert novos == antigos
        # and they keep waiting (3 comparables among them, below 5)
        assert all(
            a.score is None and a.ref_kind in ("none", "carona") for a in s.query(Analysis).all()
        )
