"""Which analysed listing becomes an alert: should_notify, new links, sensors and backlog."""

from app.ai.analyze import (
    motivo_do_silencio,
    notificar_vinculo_novo,
    process_pending,
)
from app.models import Analysis, Notification
from tests.factories import make_listing, make_search
from tests.fakes import FakePool, nota_fixa
from tests.test_analyze import EnqueueRecorder, _extraido


def test_should_notify_dedup_por_preco(sf):
    with sf() as s:
        search = make_search(s)
        listing = make_listing(s, search, price=250.0)
        analysis = Analysis(
            listing_id=listing.id, trigger="new", score=90, variant_key="iphone_13_pro_128"
        )
        s.add(analysis)
        s.add(
            Notification(
                listing_id=listing.id,
                search_id=search.id,
                chat_id="c",
                reason="new",
                text="t",
                price_at=250.0,
                status="sent",
            )
        )
        s.flush()
        assert motivo_do_silencio(s, listing, search, analysis) is not None
        listing.price = 200.0
        assert motivo_do_silencio(s, listing, search, analysis) is None
        search.chat_id = ""
        assert motivo_do_silencio(s, listing, search, analysis) is not None


def test_should_notify_exige_envio_true(sf):
    with sf() as s:
        search = make_search(s)
        for shipping in (False, None):
            listing = make_listing(s, search, shipping=shipping)
            analysis = Analysis(
                listing_id=listing.id, trigger="new", score=90, variant_key="iphone_13_pro_128"
            )
            s.add(analysis)
            assert motivo_do_silencio(s, listing, search, analysis) is not None
        elegivel = make_listing(s, search, shipping=True)
        analysis = Analysis(
            listing_id=elegivel.id, trigger="new", score=90, variant_key="iphone_13_pro_128"
        )
        s.add(analysis)
        assert motivo_do_silencio(s, elegivel, search, analysis) is None


def test_should_notify_fala_abaixo_do_teto_mesmo_sem_mediana(sf):
    """A listing below the ceiling alerts on day 1, without the 5 comparables.

    Comparing `score < search.min_score` with a None score would leave a new
    target silent at any price.
    """
    with sf() as s:
        search = make_search(s, teto_eur=120, min_score=70)
        listing = make_listing(s, search, price=100.0)
        analysis = Analysis(
            listing_id=listing.id,
            trigger="new",
            status="done",
            score=None,
            variant_key="iphone_12_pro_128",
        )
        s.add(analysis)
        s.commit()
        assert motivo_do_silencio(s, listing, search, analysis) is None


def test_should_notify_cala_variante_fora_da_lista(sf):
    """A variant outside the allowed list does not alert."""
    with sf() as s:
        search = make_search(s, variantes_permitidas="iphone_15_pro*")
        listing = make_listing(s, search, price=800.0)
        analysis = Analysis(
            listing_id=listing.id,
            trigger="new",
            status="done",
            score=95,
            variant_key="iphone_17_pro_max_256",
        )
        s.add(analysis)
        s.commit()
        assert motivo_do_silencio(s, listing, search, analysis) is not None


def test_should_notify_sem_teto_e_sem_lista_nao_mudou_nada(sf):
    """A search with no ceiling and no list behaves as before the migration."""
    with sf() as s:
        search = make_search(s, min_score=70)
        listing = make_listing(s, search, price=250.0)
        alto = Analysis(
            listing_id=listing.id,
            trigger="new",
            status="done",
            score=85,
            variant_key="iphone_13_pro_128",
        )
        s.add(alto)
        s.commit()
        assert motivo_do_silencio(s, listing, search, alto) is None
        alto.score = 69
        assert motivo_do_silencio(s, listing, search, alto) is not None


def test_vinculo_novo_alerta_sem_gastar_ia(sf):
    recorder = EnqueueRecorder()
    with sf() as s:
        primeira = make_search(s, profile_key="iphone")
        listing = make_listing(s, primeira)
        s.add(
            Analysis(
                listing_id=listing.id, trigger="new", status="done", score=90, profile_key="iphone"
            )
        )
        segunda = make_search(s, profile_key="iphone")
        s.flush()
        s.commit()
        assert notificar_vinculo_novo(sf, listing.id, segunda.id, enqueue=recorder) is True
    assert recorder.calls[0]["score"] == 90


def test_vinculo_novo_alerta_abaixo_do_teto_sem_mediana(sf):
    """A new search finds an already extracted listing with no median. Filtering
    on `Analysis.score.is_not(None)` would find nothing and return False before
    the gate."""
    with sf() as s:
        search = make_search(s, teto_eur=120, min_score=70)
        listing = make_listing(s, search, price=100.0)
        s.add(
            Analysis(
                listing_id=listing.id,
                trigger="new",
                status="done",
                score=None,
                variant_key="iphone_12_pro_128",
            )
        )
        s.commit()
        assert notificar_vinculo_novo(sf, listing.id, search.id, enqueue=EnqueueRecorder()) is True


# --- sensor vs alert: the gate lives only in enqueueing -----------------------


def test_sensor_alimenta_a_mediana_sem_notificar_na_descoberta(sf, cfg):
    with sf() as s:
        search = make_search(s, profile_key="iphone", notify_enabled=False)
        listing = make_listing(s, search, detail_fetched=True)
        s.add(
            Analysis(
                listing_id=listing.id, trigger="new", price_at=listing.price, profile_key="iphone"
            )
        )
        s.commit()
        listing_id = listing.id
    recorder = EnqueueRecorder()
    pool = FakePool([[_extraido(listing_id)]])
    process_pending(sf, pool, cfg, enqueue=recorder, pontuar=nota_fixa(95))
    assert recorder.calls == []
    with sf() as s:
        # the sensor sweeps, stores and rescores as usual: only sending is silent.
        analysis = s.query(Analysis).one()
        assert (analysis.status, analysis.score) == ("done", 95)


def test_sensor_nunca_notifica_na_queda_de_preco(sf, cfg):
    with sf() as s:
        search = make_search(s, profile_key="iphone", notify_enabled=False)
        listing = make_listing(s, search, detail_fetched=True)
        s.add(
            Analysis(
                listing_id=listing.id,
                trigger="price_drop",
                price_at=listing.price,
                profile_key="iphone",
            )
        )
        s.commit()
        listing_id = listing.id
    recorder = EnqueueRecorder()
    pool = FakePool([[_extraido(listing_id)]])
    process_pending(sf, pool, cfg, enqueue=recorder, pontuar=nota_fixa(95))
    assert recorder.calls == []


def test_notify_backlog_silencia_o_acervo_da_baseline_e_libera_depois(sf):
    with sf() as s:
        search = make_search(s, baseline_done=False, notify_backlog=False)
        listing = make_listing(s, search, price=250.0)
        analysis = Analysis(
            listing_id=listing.id, trigger="new", score=90, variant_key="iphone_13_pro_128"
        )
        s.add(analysis)
        s.flush()
        # search still in its own baseline, no backlog request: stays silent.
        assert motivo_do_silencio(s, listing, search, analysis) is not None
        search.notify_backlog = True
        assert motivo_do_silencio(s, listing, search, analysis) is None
        search.notify_backlog = False
        search.baseline_done = True
        # baseline finished: from here on it alerts, even without notify_backlog
        # (which only covers listings from before the baseline ended).
        assert motivo_do_silencio(s, listing, search, analysis) is None


def test_should_notify_cala_anuncio_que_sumiu(sf):
    # A SCORE_VERSION bump rescores thousands of listings, many already `gone`.
    with sf() as s:
        search = make_search(s)
        listing = make_listing(s, search, price=250.0)
        analysis = Analysis(
            listing_id=listing.id, trigger="new", score=90, variant_key="iphone_13_pro_128"
        )
        s.add(analysis)
        s.flush()
        assert motivo_do_silencio(s, listing, search, analysis) is None
        listing.status = "gone"
        assert motivo_do_silencio(s, listing, search, analysis) is not None
