"""Price drops: each (listing, search) pair is re-evaluated and alerted once."""

from datetime import timedelta

import pytest

from app.ai.analyze import finish_price_drops, prepare_price_drop
from app.db import utcnow
from app.models import Analysis, Listing, ListingSearch, Notification, Search
from app.sweeps import run_full_sweep, run_incremental
from tests.factories import make_listing, make_search
from tests.fakes import FakeWallapopClient, detail, item, nota_fixa


def _seed(sf, *, old_detail=False):
    with sf() as s:
        search = make_search(s, teto_eur=350, baseline_done=True)
        listing = make_listing(
            s,
            search,
            id="alvo",
            price=400,
            detail_fetched_at=(utcnow() - timedelta(days=8) if old_detail else utcnow()),
        )
        analysis = Analysis(
            listing_id=listing.id,
            trigger="new",
            status="done",
            profile_key="iphone",
            is_product=True,
            variant_key="iphone_13_pro_128",
            condition="bom",
            confidence=1.0,
        )
        s.add(analysis)
        s.add(
            Notification(
                listing_id=listing.id,
                search_id=search.id,
                chat_id=search.chat_id,
                reason="new",
                text="antigo",
                status="sent",
                price_at=400,
            )
        )
        s.commit()
        return search.id, analysis.id


@pytest.mark.parametrize("mode", ["incremental", "full", "detail"])
def test_queda_vista_na_varredura_reabre_o_alerta(sf, cfg, mode):
    search_id, _ = _seed(sf, old_detail=mode == "detail")
    client = FakeWallapopClient(
        pages=[[item("alvo", price=400 if mode == "detail" else 320)]],
        details={"alvo": detail("alvo", price=320)},
    )
    if mode == "incremental":
        run_incremental(sf, client, search_id, cfg)
    else:
        assert run_full_sweep(sf, client, search_id, cfg).drops == 1
    with sf() as s:
        alert = s.query(Notification).filter_by(search_id=search_id).one()
        assert (alert.status, alert.price_at) == ("pending", 320)


def test_finalizacao_deduplica_pares_e_reusa_a_linha(sf, cfg):
    search_id, analysis_id = _seed(sf)
    with sf() as s:
        second_id = make_search(s, teto_eur=350).id
        s.add(ListingSearch(listing_id="alvo", search_id=second_id))
        listing = s.get(Listing, "alvo")
        listing.price = 320
        original_notification_id = s.query(Notification).one().id
        work = prepare_price_drop(s, cfg, listing, 400)
        s.commit()

    assert finish_price_drops(sf, cfg, [work, work], pontuar=nota_fixa(90)) == 2

    with sf() as s:
        assert s.get(Analysis, analysis_id).score == 90
        first = s.query(Notification).filter_by(search_id=search_id).one()
        assert first.id == original_notification_id
        assert (first.status, first.price_at, first.reason) == ("pending", 320, "price_drop")
        second = s.query(Notification).filter_by(search_id=second_id).one()
        assert (second.status, second.price_at, second.reason) == ("pending", 320, "new")
        assert s.query(Notification).count() == 2


@pytest.mark.parametrize("change", ["discard", "disable", "pending"])
def test_finalizacao_reavalia_a_candidatura(sf, cfg, change):
    """Changes between collection and alert are honored."""
    search_id, _ = _seed(sf)
    with sf() as s:
        listing = s.get(Listing, "alvo")
        listing.price = 320
        work = prepare_price_drop(s, cfg, listing, 400)
        if change == "discard":
            listing.discarded = True
        elif change == "disable":
            s.get(Search, search_id).notify_enabled = False
        else:
            s.query(Notification).one().status = "pending"
        s.commit()

    assert finish_price_drops(sf, cfg, [work], pontuar=nota_fixa(90)) == 0
    with sf() as s:
        notification = s.query(Notification).one()
        assert (notification.text, notification.price_at) == ("antigo", 400)
