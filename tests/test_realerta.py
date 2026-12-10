"""Re-alert on price drop.

`_price_drop_action` is the pure state machine; `prepare/finish_price_drops` rescore
without the LLM and reuses the same Notification row per (listing, search),
never duplicating it.
"""

from datetime import timedelta

import pytest

from app.ai.analyze import _price_drop_action, finish_price_drops, prepare_price_drop
from app.ai.score import SCORE_VERSION
from app.db import make_session_factory, utcnow
from app.models import Analysis, Listing, Notification, Search
from app.sweeps import run_baseline, run_full_sweep
from app.telegram import enqueue_alert
from tests.factories import make_listing, make_search
from tests.fakes import FakeWallapopClient, item, nota_fixa


def _queda_de_preco(session, cfg, listing, prev_price, pontuar):
    """Run both steps as a sweep does, closing the session before rescoring."""
    work = prepare_price_drop(session, cfg, listing, prev_price)
    if work is None:
        return None
    sf = make_session_factory(session.get_bind())
    session.commit()
    session.close()
    return finish_price_drops(sf, cfg, [work], pontuar=pontuar)


@pytest.mark.parametrize(
    "status, queda_pct, acao",
    [
        (None, 50.0, "enqueue"),
        ("failed", 1.0, "reopen"),
        ("sent", 10.0, "realert"),
        ("sent", 15.0, "realert"),
        ("sent", 9.9, "skip"),
        ("pending", 50.0, "skip"),
    ],
    ids=[
        "nunca-avisado",
        "envio-falhou",
        "enviado-no-limiar",
        "enviado-acima-do-limiar",
        "enviado-abaixo-do-limiar",
        "ainda-na-fila",
    ],
)
def test_acao_da_queda_de_preco_depende_do_status_do_aviso(status, queda_pct, acao):
    assert _price_drop_action(status, queda_pct, 10.0, False) == acao


def test_descartado_manual_nunca_reabre_qualquer_que_seja_o_status():
    """A manual discard is final: no price drop revokes it."""
    for status in (None, "pending", "sent", "failed"):
        assert _price_drop_action(status, 90.0, 10.0, True) == "skip"


def _analise_pronta(listing, **kw) -> Analysis:
    dados = dict(
        listing_id=listing.id,
        trigger="new",
        status="done",
        is_product=True,
        score=80,
        profile_key="iphone",
    )
    dados.update(kw)
    return Analysis(**dados)


def test_sem_analise_pronta_devolve_none_e_nao_mexe_em_nada(sf, cfg):
    with sf() as s:
        search = make_search(s, price_drop_pct=10)
        listing = make_listing(s, search, price=90.0)
        s.flush()
        resultado = _queda_de_preco(s, cfg, listing, 100.0, pontuar=nota_fixa(85))
        assert resultado is None
        assert s.query(Notification).count() == 0


def test_queda_de_preco_repontua_sem_chamar_a_ia(sf, cfg):
    """The new score comes from the injected `pontuar`."""
    with sf() as s:
        search = make_search(s, price_drop_pct=10)
        listing = make_listing(s, search, price=98.0)
        analysis = _analise_pronta(listing)
        s.add(analysis)
        s.flush()
        _queda_de_preco(s, cfg, listing, 100.0, pontuar=nota_fixa(85))
        s.commit()
    with sf() as s:
        a = s.query(Analysis).one()
        assert a.score == 85  # rescored without the LLM


def test_queda_de_preco_alerta_abaixo_do_teto_sem_mediana(sf, cfg):
    """A drop below the ceiling alerts even with no median (score None)."""
    with sf() as s:
        search = make_search(s, price_drop_pct=10, min_score=70, teto_eur=120)
        listing = make_listing(s, search, price=100.0)
        s.add(_analise_pronta(listing, score=None, variant_key="iphone_12_pro_128"))
        s.flush()
        assert _queda_de_preco(s, cfg, listing, 200.0, pontuar=nota_fixa(None)) == 1
        assert s.query(Notification).count() == 1


def test_queda_abaixo_do_limiar_repontua_sem_mensagem(sf, cfg):
    """A small drop on a sent pair rescores without resending."""
    with sf() as s:
        search = make_search(s, price_drop_pct=10, min_score=70)
        listing = make_listing(s, search, price=98.0)
        analysis = _analise_pronta(listing)
        s.add(analysis)
        s.flush()
        antiga = Notification(
            listing_id=listing.id,
            search_id=search.id,
            chat_id=search.chat_id,
            reason="new",
            text="texto antigo",
            score=80,
            price_at=100.0,
            status="sent",
        )
        s.add(antiga)
        s.flush()
        antiga_id = antiga.id
        contagem = _queda_de_preco(s, cfg, listing, 100.0, pontuar=nota_fixa(85))
        s.commit()
        assert contagem == 0
    with sf() as s:
        assert s.query(Analysis).one().score == 85
        n = s.query(Notification).one()
        assert n.id == antiga_id
        assert (n.status, n.text, n.price_at) == ("sent", "texto antigo", 100.0)


def test_realerta_reusa_a_mesma_linha_nao_duplica(sf, cfg):
    with sf() as s:
        search = make_search(s, price_drop_pct=10, min_score=70)
        listing = make_listing(s, search, price=80.0)
        analysis = _analise_pronta(listing)
        s.add(analysis)
        s.flush()
        antiga = Notification(
            listing_id=listing.id,
            search_id=search.id,
            chat_id=search.chat_id,
            reason="new",
            text="texto antigo",
            score=80,
            price_at=100.0,
            status="sent",
            attempts=0,
            telegram_message_id=901,
        )
        s.add(antiga)
        s.flush()
        antiga_id = antiga.id
        contagem = _queda_de_preco(s, cfg, listing, 100.0, pontuar=nota_fixa(90))
        s.commit()
        assert contagem == 1
    with sf() as s:
        assert s.query(Notification).count() == 1  # never duplicates
        n = s.query(Notification).one()
        assert n.id == antiga_id  # same row
        assert n.status == "pending"
        assert n.telegram_message_id is None
        assert n.price_at == 80.0
        assert n.reason == "price_drop"
        assert "PRECO CAIU" in n.text
        assert "100€ para 80€" in n.text or "100" in n.text


def test_realerta_nao_apaga_id_de_entrega_incerta_para_auditoria(sf):
    """Reopening must not erase the only proof of an ambiguous delivery."""
    with sf() as s:
        search = make_search(s)
        listing = make_listing(s, search, price=80.0)
        analysis = _analise_pronta(listing)
        s.add(analysis)
        s.add(
            Notification(
                listing_id=listing.id,
                search_id=search.id,
                chat_id=search.chat_id,
                reason="new",
                text="entrega incerta",
                price_at=100.0,
                status="delivery_unknown",
                telegram_message_id=902,
            )
        )
        s.flush()

        enqueue_alert(s, listing, analysis, "price_drop", search, realert=True)
        s.commit()

    with sf() as s:
        notification = s.query(Notification).one()
        assert (notification.status, notification.telegram_message_id, notification.text) == (
            "delivery_unknown",
            902,
            "entrega incerta",
        )


def test_enqueue_quando_par_nunca_foi_notificado(sf, cfg):
    """A pair never notified gets a normal alert, without the re-alert header."""
    with sf() as s:
        search = make_search(s, price_drop_pct=10, min_score=70)
        listing = make_listing(s, search, price=80.0)
        analysis = _analise_pronta(listing)
        s.add(analysis)
        s.flush()
        # "enqueue" needs no threshold
        contagem = _queda_de_preco(s, cfg, listing, 80.8, pontuar=nota_fixa(90))
        s.commit()
        assert contagem == 1
    with sf() as s:
        n = s.query(Notification).one()
        assert n.reason == "new"
        assert n.status == "pending"
        assert "PRECO CAIU" not in n.text


def test_failed_reabre_a_mesma_linha_mesmo_com_queda_pequena(sf, cfg):
    with sf() as s:
        search = make_search(s, price_drop_pct=10, min_score=70)
        listing = make_listing(s, search, price=99.0)
        analysis = _analise_pronta(listing)
        s.add(analysis)
        s.flush()
        antiga = Notification(
            listing_id=listing.id,
            search_id=search.id,
            chat_id=search.chat_id,
            reason="new",
            text="texto antigo",
            score=80,
            price_at=100.0,
            status="failed",
            attempts=5,
            error="timeout",
        )
        s.add(antiga)
        s.flush()
        antiga_id = antiga.id
        # "reopen" needs no threshold
        contagem = _queda_de_preco(s, cfg, listing, 100.0, pontuar=nota_fixa(85))
        s.commit()
        assert contagem == 1
    with sf() as s:
        assert s.query(Notification).count() == 1
        n = s.query(Notification).one()
        assert n.id == antiga_id
        assert n.status == "pending"
        assert n.attempts == 0
        assert n.error is None
        assert "PRECO CAIU" not in n.text  # reopen is not a re-alert


def test_descartado_manual_nao_reabre_mas_ainda_repontua(sf, cfg):
    with sf() as s:
        search = make_search(s, price_drop_pct=10, min_score=70)
        listing = make_listing(s, search, price=50.0, discarded=True)
        analysis = _analise_pronta(listing)
        s.add(analysis)
        s.flush()
        antiga = Notification(
            listing_id=listing.id,
            search_id=search.id,
            chat_id=search.chat_id,
            reason="new",
            text="texto antigo",
            score=80,
            price_at=100.0,
            status="sent",
        )
        s.add(antiga)
        s.flush()
        contagem = _queda_de_preco(s, cfg, listing, 100.0, pontuar=nota_fixa(95))
        s.commit()
        assert contagem == 0
    with sf() as s:
        n = s.query(Notification).one()
        assert (n.status, n.text) == ("sent", "texto antigo")  # never reopens
        a = s.query(Analysis).one()
        assert a.score == 95


def test_queda_fatiada_realerta_contra_o_preco_do_ultimo_envio(sf, cfg):
    """Gradual drops add up against the price last sent for the pair (`price_at`)."""
    with sf() as s:
        search = make_search(s, price_drop_pct=10, min_score=70)
        listing = make_listing(s, search, price=94.0)
        s.add(_analise_pronta(listing))
        s.flush()
        s.add(
            Notification(
                listing_id=listing.id,
                search_id=search.id,
                chat_id=search.chat_id,
                reason="new",
                text="texto antigo",
                score=80,
                price_at=100.0,
                status="sent",
            )
        )
        s.flush()
        # first step: 6% off 100, no alert
        assert _queda_de_preco(s, cfg, listing, 100.0, pontuar=nota_fixa(85)) == 0
        listing = s.get(Listing, listing.id)
        listing.price = 88.0
        assert _queda_de_preco(s, cfg, listing, 94.0, pontuar=nota_fixa(85)) == 1
        s.commit()
    with sf() as s:
        n = s.query(Notification).one()
        assert (n.status, n.reason, n.price_at) == ("pending", "price_drop", 88.0)
        assert "PRECO CAIU" in n.text


def test_preco_que_subiu_desde_o_envio_nao_realerta(sf, cfg):
    """A price raised and then lowered is still above what was last sent."""
    with sf() as s:
        search = make_search(s, price_drop_pct=10, min_score=70)
        listing = make_listing(s, search, price=150.0)
        s.add(_analise_pronta(listing))
        s.flush()
        s.add(
            Notification(
                listing_id=listing.id,
                search_id=search.id,
                chat_id=search.chat_id,
                reason="new",
                text="texto antigo",
                score=80,
                price_at=100.0,
                status="sent",
            )
        )
        s.flush()
        assert _queda_de_preco(s, cfg, listing, 200.0, pontuar=nota_fixa(85)) == 0
        s.commit()
    with sf() as s:
        assert s.query(Notification).one().text == "texto antigo"


def test_busca_sensor_repontua_mas_nunca_realerta(sf, cfg):
    with sf() as s:
        search = make_search(s, price_drop_pct=10, min_score=70, notify_enabled=False)
        listing = make_listing(s, search, price=80.0)
        analysis = _analise_pronta(listing)
        s.add(analysis)
        s.flush()
        contagem = _queda_de_preco(s, cfg, listing, 100.0, pontuar=nota_fixa(95))
        s.commit()
        assert contagem == 0
    with sf() as s:
        assert s.query(Notification).count() == 0
        assert s.query(Analysis).one().score == 95  # the sensor still rescores


def test_score_none_apos_repontuar_nao_notifica_nem_quebra(sf, cfg):
    def pontuar_ambiguo(_session, _cfg, _listing, analysis):
        analysis.score = None

    with sf() as s:
        search = make_search(s, price_drop_pct=10, min_score=70)
        listing = make_listing(s, search, price=80.0)
        antiga = Notification(
            listing_id=listing.id,
            search_id=search.id,
            chat_id=search.chat_id,
            reason="new",
            text="texto antigo",
            score=80,
            price_at=100.0,
            status="sent",
        )
        s.add(antiga)
        analysis = _analise_pronta(listing)
        s.add(analysis)
        s.flush()
        contagem = _queda_de_preco(s, cfg, listing, 100.0, pontuar=pontuar_ambiguo)
        s.commit()
        assert contagem == 0
    with sf() as s:
        n = s.query(Notification).one()
        assert n.text == "texto antigo"  # untouched


def test_run_full_sweep_realerta_com_scorer_real(sf, cfg):
    """The re-alert score comes from the real statistics, not a stub.

    Median 400, drop to 320: 20% off gives score 84.
    """
    with sf() as s:
        search = make_search(s, price_drop_pct=10, min_score=70, baseline_done=False)
        search_id = search.id
        s.commit()

    run_baseline(sf, FakeWallapopClient(pages=[[item("alvo", price=400.0)]]), search_id, cfg)

    with sf() as s:
        search = s.get(Search, search_id)
        # five analyzed comparables of the same variant: median 400
        for i, preco in enumerate([380.0, 400.0, 400.0, 420.0, 400.0]):
            quando = utcnow() - timedelta(days=i + 1)
            comp = make_listing(s, search, price=preco, first_seen_at=quando, last_seen_at=quando)
            s.add(
                Analysis(
                    listing_id=comp.id,
                    trigger="new",
                    status="done",
                    profile_key="iphone",
                    is_product=True,
                    variant_key="iphone_13_pro_128",
                    condition="bom",
                    confidence=1.0,
                )
            )
        alvo = Analysis(
            listing_id="alvo",
            trigger="new",
            status="done",
            profile_key="iphone",
            is_product=True,
            variant_key="iphone_13_pro_128",
            condition="bom",
            confidence=1.0,
        )
        s.add(alvo)
        # the re-alert reuses this row
        s.add(
            Notification(
                listing_id="alvo",
                search_id=search_id,
                chat_id=search.chat_id,
                reason="new",
                text="texto antigo",
                score=70,
                price_at=400.0,
                status="sent",
            )
        )
        s.commit()
        alvo_id = alvo.id

    client = FakeWallapopClient(pages=[[item("alvo", price=320.0)]])
    result = run_full_sweep(sf, client, search_id, cfg)
    assert result.drops == 1

    with sf() as s:
        analysis = s.get(Analysis, alvo_id)
        # median 400, target at 320: 20% off
        assert analysis.ref_kind == "exact"
        assert analysis.ref_price == 400.0
        assert analysis.discount_pct == 0.2
        assert analysis.score == 84
        assert analysis.score_version == SCORE_VERSION

        assert s.query(Notification).filter_by(listing_id="alvo").count() == 1
        n = s.query(Notification).filter_by(listing_id="alvo", search_id=search_id).one()
        assert n.status == "waiting_seller"
        assert n.reason == "price_drop"
        assert "PRECO CAIU" in n.text
        assert n.price_at == 320.0
        assert n.score == 84


def test_repontuacao_nao_reenvia_alerta_ja_enviado_quando_preco_mudou(sf, cfg):
    """Rescoring without a real drop does not reopen a sent alert."""
    import json as _json

    from app.ai.analyze import repontuar_pendentes

    with sf() as s:
        search = make_search(s, profile_key="iphone")
        lst = make_listing(s, search, detail_fetched=True, price=250.0)
        s.add(
            Analysis(
                listing_id=lst.id,
                trigger="new",
                price_at=250.0,
                profile_key="iphone",
                status="done",
                is_product=True,
                score=None,
                ref_kind="none",
                score_version=SCORE_VERSION,
                scored_at=utcnow() - timedelta(hours=7),
                extracted=_json.dumps(
                    {
                        "is_target": True,
                        "confidence": 1.0,
                        "model": "iphone 13 pro",
                        "storage_gb": 128,
                    }
                ),
            )
        )
        s.flush()
        s.add(
            Notification(
                listing_id=lst.id,
                search_id=search.id,
                chat_id="-1",
                reason="new",
                text="x",
                status="sent",
                price_at=250.0,
            )
        )
        lst.price = 255.0
        s.commit()

    def pontuar(s, cfg, listing, analysis):
        analysis.score = 90
        analysis.score_version = SCORE_VERSION
        analysis.scored_at = utcnow()

    repontuar_pendentes(sf, cfg, pontuar=pontuar)
    with sf() as s:
        notif = s.query(Notification).one()
        assert notif.status == "sent"
        assert notif.price_at == 250.0
