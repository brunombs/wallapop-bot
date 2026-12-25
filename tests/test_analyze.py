"""AI queue orchestrator: who enters the batch, in which order, and what comes out."""

import json
from dataclasses import replace
from datetime import timedelta

import pytest

from app.ai.analyze import (
    ESPERA_POR_DETALHE_MIN,
    fila_por_perfil,
    motivo_do_silencio,
    process_pending,
    repontuar_pendentes,
)
from app.ai.extract import MAX_ATTEMPTS, payload
from app.ai.providers import AllProvidersExhausted, MalformedResponse
from app.ai.score import SCORE_VERSION
from app.config import Config
from app.db import utcnow
from app.models import Analysis, Listing, Notification, Search
from tests.factories import make_comparaveis, make_listing, make_search
from tests.fakes import FakePool, nota_fixa


class EnqueueRecorder:
    def __init__(self):
        self.calls = []

    def __call__(self, session, listing, analysis, reason, search):
        self.calls.append({"listing": listing.id, "score": analysis.score, "reason": reason})


def _extraido(listing_id, **kw) -> dict:
    base = {
        "id": listing_id,
        "is_target": True,
        "confidence": 0.9,
        "model": "iphone 13 pro",
        "storage": 128,
    }
    base.update(kw)
    return base


# Payload of an already extracted listing, for tests that need a finished
# analysis without going through the batch. The rescorer re-derives the keys
# from here, so an empty `extracted` would prove the opposite. `storage_gb` and
# full confidence land on the same curve point test_score.py checks: median
# 400 EUR, listing at 320, 20% off, score 84.
PAYLOAD_IPHONE = json.dumps(
    {"is_target": True, "confidence": 1.0, "model": "iphone 13 pro", "storage_gb": 128}
)


def _pendente(sf, profile_key="iphone", **listing_kw):
    listing_kw.setdefault("detail_fetched", True)
    with sf() as s:
        search = make_search(s, profile_key=profile_key)
        listing = make_listing(s, search, **listing_kw)
        s.add(
            Analysis(
                listing_id=listing.id,
                trigger="new",
                price_at=listing.price,
                profile_key=profile_key,
            )
        )
        s.commit()
        return search.id, listing.id


def test_lote_extrai_e_a_analise_fica_pronta(sf, cfg):
    _sid, listing_id = _pendente(sf)
    pool = FakePool([[_extraido(listing_id, condition="excelente")]])
    assert process_pending(sf, pool, cfg, enqueue=EnqueueRecorder()) == 1
    assert len(pool.calls) == 1  # one batch, one request
    with sf() as s:
        analysis = s.query(Analysis).one()
        assert (analysis.status, analysis.is_product) == ("done", True)
        assert analysis.variant_key == "iphone_13_pro_128"
        assert payload(analysis)["evidence"]


def test_process_pending_respeita_ids_selecionados_sem_reabrir_irma_done(sf, cfg):
    # the queue serves the newest first: the last one created is picked
    _sid, fora_do_limite = _pendente(sf)
    _sid, listing_id = _pendente(sf)
    with sf() as s:
        pendente = s.query(Analysis).filter_by(listing_id=listing_id).one()
        # a pending row next to a `done` sibling only exists as a flagged
        # reopening; without the flag the queue would close it as a repeat
        from app.products.base import VEREDITO_TITULO_NOVO

        pendente.verdict = VEREDITO_TITULO_NOVO
        selecionada = pendente.id
        irma = Analysis(
            listing_id=listing_id,
            trigger="new",
            status="done",
            profile_key="iphone",
            score=30,
            score_version=SCORE_VERSION,
            scored_at=utcnow(),
        )
        s.add(irma)
        s.commit()
        irma_id = irma.id
    recorder = EnqueueRecorder()
    pool = FakePool([[_extraido(listing_id)]])

    assert process_pending(sf, pool, cfg, limit=1, enqueue=recorder, pontuar=nota_fixa(90)) == 1

    with sf() as s:
        assert s.get(Analysis, selecionada).score == 90
        assert s.get(Analysis, irma_id).score == 30
        pendente = s.query(Analysis).filter_by(listing_id=fora_do_limite).one()
        assert (pendente.status, pendente.score) == ("pending", None)
    assert [(c["listing"], c["score"]) for c in recorder.calls] == [(listing_id, 90)]


def test_fila_fecha_sem_ia_a_repeticao_de_quem_ja_tem_veredito(sf, cfg):
    """Listings the AI already refused and that were requeued are closed without
    calling the AI."""
    from app.ai.analyze import MOTIVO_REPETICAO
    from app.products.base import VEREDITO_TITULO_NOVO

    with sf() as s:
        search = make_search(s, profile_key="iphone")
        repetido, reaberto, sem_decisao = (
            make_listing(s, search, detail_fetched=True) for _ in range(3)
        )
        s.add_all(
            [
                Analysis(
                    listing_id=repetido.id,
                    trigger="new",
                    profile_key="iphone",
                    status="skipped",
                    is_product=False,
                ),
                Analysis(
                    listing_id=reaberto.id,
                    trigger="new",
                    profile_key="iphone",
                    status="skipped",
                    is_product=False,
                ),
                Analysis(
                    listing_id=sem_decisao.id,
                    trigger="new",
                    profile_key="iphone",
                    status="skipped",
                    verdict="pulado: anuncio descartado ou fora do ar",
                ),
            ]
        )
        s.flush()
        for listing, verdict in (
            (repetido, ""),
            (reaberto, VEREDITO_TITULO_NOVO),
            (sem_decisao, ""),
        ):
            s.add(
                Analysis(
                    listing_id=listing.id,
                    trigger="new",
                    profile_key="iphone",
                    price_at=listing.price,
                    verdict=verdict,
                )
            )
        s.commit()
        ids = (repetido.id, reaberto.id, sem_decisao.id)
    pool = FakePool([[_extraido(ids[1]), _extraido(ids[2])]])
    process_pending(sf, pool, cfg, enqueue=EnqueueRecorder())
    assert sorted(pool.calls[0]["ids"]) == sorted(ids[1:])
    with sf() as s:
        ultima = s.query(Analysis).filter_by(listing_id=ids[0]).order_by(Analysis.id.desc()).first()
        assert (ultima.status, ultima.verdict) == ("skipped", MOTIVO_REPETICAO)


def test_sem_nota_ninguem_e_notificado(sf, cfg):
    """Extraction does not produce a score: it comes from the statistics."""
    _pendente(sf)
    recorder = EnqueueRecorder()
    with sf() as s:
        listing_id = s.query(Listing).one().id
    pool = FakePool([[_extraido(listing_id)]])
    process_pending(sf, pool, cfg, enqueue=recorder)
    assert recorder.calls == []
    with sf() as s:
        assert s.query(Analysis).one().score is None


def test_process_pending_enfileira_abaixo_do_teto_sem_mediana(sf):
    """The second step of `_resolver` must not skip a None score: below the
    ceiling, the alert is enqueued even without a median."""
    search_id, listing_id = _pendente(sf, profile_key="iphone")
    with sf() as s:
        busca = s.get(Search, search_id)
        busca.teto_eur = 300  # the factory listing costs 250
        busca.min_score = 70
        s.commit()
    rec = EnqueueRecorder()
    pool = FakePool([[_extraido(listing_id)]])
    process_pending(sf, pool, Config(), enqueue=rec, pontuar=nota_fixa(None))
    assert [c["listing"] for c in rec.calls] == [listing_id]


def test_com_nota_acima_do_corte_a_busca_vinculada_e_avisada(sf, cfg):
    _sid, listing_id = _pendente(sf)
    recorder = EnqueueRecorder()
    pool = FakePool([[_extraido(listing_id)]])
    process_pending(sf, pool, cfg, enqueue=recorder, pontuar=nota_fixa(88))
    assert recorder.calls == [{"listing": listing_id, "score": 88, "reason": "new"}]


@pytest.mark.parametrize(
    "declaracao",
    [
        "Se mojo por dentro.",
        "Se mojó en la piscina.",
        "Se mojaron durante la lluvia.",
        "Está mojado y oxidado.",
        "Se cayo al agua.",
        "Se cayó al agua.",
        "Se cayeron al agua.",
        "Tiene dano por agua.",
        "Tiene daño por agua.",
    ],
)
def test_dano_por_agua_e_defeito_grave_e_nunca_alerta(sf, cfg, declaracao):
    """Water damage is a severe defect and always zeroes the score."""
    with sf() as s:
        search = make_search(s, profile_key="iphone", min_score=70)
        make_comparaveis(s, search, [380.0, 400.0, 400.0, 420.0, 400.0])
        listing = make_listing(
            s,
            search,
            price=200.0,
            detail_fetched=True,
            description=f"iPhone funcionando. {declaracao}",
        )
        listing_id = listing.id
        s.add(
            Analysis(
                listing_id=listing_id, trigger="new", price_at=listing.price, profile_key="iphone"
            )
        )
        s.commit()

    # The AI omits the defect: the protection must come from the seller's text.
    extraido = _extraido(listing_id, condition="excelente", defects=[], confidence=1.0)
    recorder = EnqueueRecorder()
    process_pending(sf, FakePool([[extraido]]), cfg, enqueue=recorder)

    with sf() as s:
        analysis = s.query(Analysis).filter_by(listing_id=listing_id).one()
        assert analysis.condition == "defeito_grave"
        assert analysis.score == 0
        assert s.query(Notification).count() == 0
    assert recorder.calls == []


def test_anuncio_reservado_nao_enfileira_alerta(sf, cfg):
    _sid, listing_id = _pendente(sf, reserved=True)
    recorder = EnqueueRecorder()
    process_pending(
        sf, FakePool([[_extraido(listing_id)]]), cfg, enqueue=recorder, pontuar=nota_fixa(95)
    )
    assert recorder.calls == []


def test_nota_abaixo_do_corte_da_busca_silencia(sf, cfg):
    _sid, listing_id = _pendente(sf)
    recorder = EnqueueRecorder()
    process_pending(
        sf, FakePool([[_extraido(listing_id)]]), cfg, enqueue=recorder, pontuar=nota_fixa(40)
    )
    assert recorder.calls == []


def _passa_a_espera(sf):
    """Pretend the wait between failed attempts is over."""
    with sf() as s:
        for analysis in s.query(Analysis).filter(Analysis.analyzed_at.is_not(None)):
            analysis.analyzed_at -= timedelta(hours=1)
        s.commit()


def test_exaustao_na_analise_preserva_a_fila(sf, cfg):
    _pendente(sf)
    pool = FakePool([AllProvidersExhausted("fim")])
    assert process_pending(sf, pool, cfg, enqueue=EnqueueRecorder()) == 0
    with sf() as s:
        analysis = s.query(Analysis).one()
        assert (analysis.status, analysis.attempts) == ("pending", 0)


def test_malformada_reenfileira_com_exclude_e_depois_falha(sf, cfg):
    _pendente(sf)
    for _ in range(MAX_ATTEMPTS):
        _passa_a_espera(sf)
        pool = FakePool([MalformedResponse("fake-analyze", "sem json")])
        process_pending(sf, pool, cfg, enqueue=EnqueueRecorder())
        # the retry does not go back to the model that just failed
        assert pool.calls[0]["exclude"] in (set(), {"fake-analyze"})
    with sf() as s:
        analysis = s.query(Analysis).one()
        assert (analysis.status, analysis.attempts) == ("failed", MAX_ATTEMPTS)


def test_modelos_ruins_por_uns_minutos_nao_perdem_o_anuncio(sf, cfg):
    _sid, listing_id = _pendente(sf)
    chamadas = 0
    for _ in range(10):
        pool = FakePool([MalformedResponse("fake-analyze", "sem json")])
        process_pending(sf, pool, cfg, enqueue=EnqueueRecorder())
        chamadas += len(pool.calls)
    assert chamadas == 2
    with sf() as s:
        assert s.query(Analysis).one().status == "pending"

    _passa_a_espera(sf)
    recorder = EnqueueRecorder()
    pool = FakePool([[_extraido(listing_id)]])
    assert process_pending(sf, pool, cfg, enqueue=recorder, pontuar=nota_fixa(90)) == 1
    assert len(recorder.calls) == 1


def test_anuncio_em_espera_nao_segura_os_outros(sf, cfg):
    _pendente(sf)
    for _ in range(2):
        pool = FakePool([MalformedResponse("fake-analyze", "sem json")])
        process_pending(sf, pool, cfg, enqueue=EnqueueRecorder())
    _sid, novo = _pendente(sf)
    pool = FakePool([[_extraido(novo)]])
    assert process_pending(sf, pool, cfg, enqueue=EnqueueRecorder()) == 1
    assert pool.calls[0]["ids"] == [novo]


@pytest.mark.parametrize("onde", ["nota", "aviso"])
def test_processo_morto_no_meio_do_lote_nao_perde_alerta(sf, cfg, onde):
    """Whatever was not alerted yet must still be on the rescoring queue."""
    ids = [_pendente(sf)[1] for _ in range(3)]
    avisados = EnqueueRecorder()
    pontuados = []

    class Morte(BaseException):
        pass

    def pontuar(session, cfg, listing, analysis):
        pontuados.append(listing.id)
        if onde == "nota" and len(pontuados) == 2:
            raise Morte
        nota_fixa(90)(session, cfg, listing, analysis)
        analysis.score_version = SCORE_VERSION

    def enqueue(session, listing, analysis, reason, search):
        if onde == "aviso" and len(avisados.calls) == 1:
            raise Morte
        avisados(session, listing, analysis, reason=reason, search=search)

    with pytest.raises(Morte):
        process_pending(
            sf, FakePool([[_extraido(i) for i in ids]]), cfg, enqueue=enqueue, pontuar=pontuar
        )
    assert len(avisados.calls) == 1

    onde = "ja voltou"
    repontuar_pendentes(sf, cfg, enqueue=enqueue, pontuar=pontuar)
    assert len(avisados.calls) == 3


def test_aviso_que_quebra_nao_derruba_os_outros_nem_a_nota(sf, cfg):
    ids = [_pendente(sf)[1] for _ in range(3)]
    avisados = []

    def enqueue(session, listing, analysis, reason, search):
        if listing.id == ids[0]:
            raise ValueError("texto impossivel")
        avisados.append(listing.id)

    process_pending(
        sf,
        FakePool([[_extraido(i) for i in ids]]),
        cfg,
        enqueue=enqueue,
        pontuar=nota_fixa(90),
    )
    assert sorted(avisados) == sorted(ids[1:])
    with sf() as s:
        assert [a.score for a in s.query(Analysis)] == [90, 90, 90]


def test_retentativa_exclui_o_provedor_que_falhou(sf, cfg):
    _pendente(sf)
    process_pending(
        sf, FakePool([MalformedResponse("fake-analyze", "x")]), cfg, enqueue=EnqueueRecorder()
    )
    pool = FakePool([MalformedResponse("fake-analyze", "x")])
    process_pending(sf, pool, cfg, enqueue=EnqueueRecorder())
    assert pool.calls[0]["exclude"] == {"fake-analyze"}


def test_descartado_fecha_sem_gastar_ia(sf, cfg):
    _pendente(sf, discarded=True)
    pool = FakePool([])
    assert process_pending(sf, pool, cfg, enqueue=EnqueueRecorder()) == 1
    assert pool.calls == []
    with sf() as s:
        assert s.query(Analysis).one().status == "skipped"


def test_anuncio_sem_detalhe_espera_e_depois_entra_no_lote(sf, cfg):
    """The detail improves extraction, but waiting for it forever is worse."""
    _sid, listing_id = _pendente(sf, detail_fetched=False)
    assert process_pending(sf, FakePool([]), cfg, enqueue=EnqueueRecorder()) == 0
    with sf() as s:
        analysis = s.query(Analysis).one()
        analysis.created_at = utcnow() - timedelta(minutes=ESPERA_POR_DETALHE_MIN + 1)
        s.commit()
    pool = FakePool([[_extraido(listing_id)]])
    assert process_pending(sf, pool, cfg, enqueue=EnqueueRecorder()) == 1


def test_anuncio_sem_detalhe_espera_poucos_minutos(sf, cfg):
    """The detail only arrives in the pass that created the listing; after that,
    waiting 15 min only delays the alert."""
    _sid, listing_id = _pendente(sf, detail_fetched=False)
    with sf() as s:
        s.query(Analysis).one().created_at = utcnow() - timedelta(minutes=4)
        s.commit()
    pool = FakePool([[_extraido(listing_id)]])
    assert process_pending(sf, pool, cfg, enqueue=EnqueueRecorder()) == 1


def test_lote_nao_passa_do_tamanho_configurado(sf, cfg):
    from dataclasses import replace

    ids = []
    with sf() as s:
        search = make_search(s, profile_key="iphone")
        for _ in range(5):
            listing = make_listing(s, search, detail_fetched=True)
            s.add(
                Analysis(
                    listing_id=listing.id,
                    trigger="new",
                    profile_key="iphone",
                    price_at=listing.price,
                )
            )
            ids.append(listing.id)
        s.commit()
    pool = FakePool(
        [
            [_extraido(i) for i in ids[:2]],
            [_extraido(i) for i in ids[2:4]],
            [_extraido(i) for i in ids[4:]],
        ]
    )
    process_pending(sf, pool, replace(cfg, ai_batch_size=2), limit=10, enqueue=EnqueueRecorder())
    assert [len(c["ids"]) for c in pool.calls] == [2, 2, 1]


def test_anuncio_recem_chegado_passa_na_frente_da_fila(sf, cfg):
    """On busy days, a genuinely new listing does not wait behind old ones.

    A first-come queue let old reanalyses block every new listing until the
    quota reset. Good Wallapop offers vanish in minutes; the backlog drains when
    the queue empties.
    """
    with sf() as s:
        search = make_search(s, profile_key="iphone")
        antigo = make_listing(s, search, detail_fetched=True)
        novo = make_listing(s, search, detail_fetched=True)
        s.add(
            Analysis(
                listing_id=antigo.id,
                trigger="new",
                profile_key="iphone",
                price_at=antigo.price,
                created_at=utcnow() - timedelta(hours=3),
            )
        )
        s.add(
            Analysis(listing_id=novo.id, trigger="new", profile_key="iphone", price_at=novo.price)
        )
        s.commit()
        novo_id = novo.id
    pool = FakePool([[_extraido(novo_id)]])
    process_pending(sf, pool, replace(cfg, ai_batch_size=1), limit=1, enqueue=EnqueueRecorder())
    assert pool.calls[0]["ids"] == [novo_id]


def test_um_lote_nunca_mistura_perfis(sf, cfg):
    with sf() as s:
        for chave, titulo in (("iphone", "iPhone 13 Pro"), ("rayban", "Ray-Ban Meta gen 2")):
            search = make_search(s, profile_key=chave)
            listing = make_listing(s, search, title=titulo, detail_fetched=True)
            s.add(
                Analysis(
                    listing_id=listing.id, trigger="new", profile_key=chave, price_at=listing.price
                )
            )
        s.commit()
    pool = FakePool([[], []])
    process_pending(sf, pool, cfg, enqueue=EnqueueRecorder())
    assert [len(c["ids"]) for c in pool.calls] == [1, 1]
    assert pool.calls[0]["schema"] != pool.calls[1]["schema"]


def test_fila_justa_divide_o_ciclo_entre_os_perfis_com_trabalho(sf, cfg):
    from app.ai.analyze import fila_pendente

    with sf() as s:
        for chave, quantos in (("iphone", 6), ("rayban", 2)):
            search = make_search(s, profile_key=chave)
            for _ in range(quantos):
                listing = make_listing(s, search, detail_fetched=True)
                s.add(
                    Analysis(
                        listing_id=listing.id,
                        trigger="new",
                        profile_key=chave,
                        price_at=listing.price,
                    )
                )
        s.commit()
    with sf() as s:
        escolhidas = fila_por_perfil(s, fila_pendente(), [Analysis.created_at, Analysis.id], 4)
        perfis = [a.profile_key for a in escolhidas]
    assert len(escolhidas) == 4
    # the large search does not monopolize: the small one gets its share
    assert perfis.count("rayban") == 2


def test_em_dia_de_fila_cada_chamada_sai_cheia(sf, cfg):
    """On busy days every call goes out full.

    Splitting the cycle cap across profiles gave batches of 3 with a configured
    batch of 8. Quota is per request: a half batch costs double."""
    with sf() as s:
        for chave, titulo in (
            ("iphone", "iPhone 13 Pro"),
            ("watch", "Apple Watch Series 10"),
            ("macbook", "MacBook Air M1"),
        ):
            search = make_search(s, profile_key=chave)
            for _ in range(10):
                listing = make_listing(s, search, title=titulo, detail_fetched=True)
                s.add(
                    Analysis(
                        listing_id=listing.id,
                        trigger="new",
                        profile_key=chave,
                        price_at=listing.price,
                    )
                )
        s.commit()
    pool = FakePool([[], []])
    process_pending(sf, pool, replace(cfg, ai_batch_size=8), limit=10, enqueue=EnqueueRecorder())
    assert [len(c["ids"]) for c in pool.calls] == [8, 8]


def test_fila_pendente_so_entrega_anuncio_com_envio_true(sf):
    from app.ai.analyze import fila_pendente

    with sf() as s:
        search = make_search(s, profile_key="iphone")
        for shipping in (True, False, None):
            listing = make_listing(s, search, shipping=shipping, detail_fetched=True)
            s.add(
                Analysis(
                    listing_id=listing.id,
                    trigger="new",
                    profile_key="iphone",
                    price_at=listing.price,
                )
            )
        s.commit()
    with sf() as s:
        escolhidas = s.execute(fila_pendente()).scalars().all()
        envios = [s.get(Listing, a.listing_id).shipping for a in escolhidas]
        assert envios == [True]


# --- the shipping requirement across the whole funnel ---------------------------


class TestExigeEnvioNoFunil:
    """The shipping requirement must hold at all three points, not only the first.

    Fixing only `sweeps.enfileirar_analise` left listings stuck in the queue with
    `attempts=0`, enqueued by one guard and blocked by another. The queue
    (`_fila_pendente`) and `motivo_do_silencio` need the same `shipping is True` rule.
    """

    def test_fila_aceita_carro_de_busca_que_dispensa_envio(self, sf):
        from app.ai.analyze import fila_pendente

        with sf() as s:
            busca = make_search(s, profile_key="generico")
            busca.exige_envio = False
            listing = make_listing(
                s, busca, title="BMW Serie 1 118d 2017", shipping=False, detail_fetched=True
            )
            s.add(
                Analysis(
                    listing_id=listing.id, trigger="new", status="pending", profile_key="generico"
                )
            )
            s.commit()
            assert len(s.execute(fila_pendente()).scalars().all()) == 1

    def test_fila_continua_barrando_quem_exige_envio(self, sf):
        from app.ai.analyze import fila_pendente

        with sf() as s:
            busca = make_search(s)  # exige_envio=True
            listing = make_listing(
                s, busca, title="iPhone 13 mini", shipping=False, detail_fetched=True
            )
            s.add(
                Analysis(
                    listing_id=listing.id, trigger="new", status="pending", profile_key="iphone"
                )
            )
            s.commit()
            assert s.execute(fila_pendente()).scalars().all() == []

    def test_should_notify_alerta_carro_sem_envio(self, sf):

        with sf() as s:
            busca = make_search(
                s, profile_key="generico", min_score=70, teto_eur=11000, margem_pct=0
            )
            busca.exige_envio = False
            listing = make_listing(
                s, busca, title="BMW Serie 1 118d 2017", shipping=False, price=9000.0
            )
            analysis = Analysis(
                listing_id=listing.id,
                trigger="new",
                status="done",
                is_product=True,
                score=55,
                profile_key="generico",
                variant_key="bmw_serie_1",
            )
            s.add(analysis)
            s.commit()
            assert motivo_do_silencio(s, listing, busca, analysis) is None

    def test_should_notify_cala_sem_envio_quando_a_busca_exige(self, sf):

        with sf() as s:
            busca = make_search(s, min_score=70)
            listing = make_listing(s, busca, title="iPhone 13 mini", shipping=False, price=100.0)
            analysis = Analysis(
                listing_id=listing.id,
                trigger="new",
                status="done",
                is_product=True,
                score=90,
                profile_key="iphone",
                variant_key="iphone_13_mini_128",
            )
            s.add(analysis)
            s.commit()
            assert motivo_do_silencio(s, listing, busca, analysis) is not None


def test_analise_pronta_grava_o_lixo_do_anuncio(sf, cfg):
    _sid, junk = _pendente(sf, description="Se vende para piezas")
    _sid, limpo = _pendente(sf, description="Impecable")
    pool = FakePool([[_extraido(junk), _extraido(limpo)]])
    process_pending(sf, pool, cfg, enqueue=EnqueueRecorder(), pontuar=nota_fixa(90))
    with sf() as s:
        assert s.get(Listing, junk).lixo
        assert s.get(Listing, limpo).lixo is None
