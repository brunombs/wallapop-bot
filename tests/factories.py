"""Factories for valid test objects."""

import itertools
import json
from dataclasses import replace
from datetime import timedelta

from app.ai.score import SCORE_VERSION
from app.db import utcnow
from app.models import Analysis, Listing, ListingSearch, Search
from app.worker import Worker
from tests.fakes import FakePool, FakeWallapopClient

_seq = itertools.count(1)


def make_search(session, **kw) -> Search:
    defaults = dict(
        name=f"busca {next(_seq)}",
        url="https://es.wallapop.com/search?keywords=iphone+13+pro",
        # with `is_shippable`: the default search requires shipping, like any
        # electronics search (`Search.exige_envio` reads this)
        api_params='{"keywords": "iphone 13 pro", "source": "search_box", '
        '"latitude": "40.4168", "longitude": "-3.7038", '
        '"is_shippable": "true"}',
        chat_id="-100200300",
        baseline_done=True,
    )
    defaults.update(kw)
    search = Search(**defaults)
    session.add(search)
    session.flush()
    return search


def make_listing(session, search=None, **kw) -> Listing:
    """Global listing; with a search, it is linked to it (N:N)."""
    n = next(_seq)
    defaults = dict(
        id=f"item{n}",
        title="iPhone 13 Pro 128GB",
        price=250.0,
        shipping=True,
        web_url=f"https://es.wallapop.com/item/item-{n}",
    )
    defaults.update(kw)
    listing = Listing(**defaults)
    session.add(listing)
    session.flush()
    if search is not None:
        session.add(ListingSearch(listing_id=listing.id, search_id=search.id))
        session.flush()
    return listing


def make_comparaveis(
    session, search, precos, variante="iphone_13_pro_128", profile_key="iphone"
) -> None:
    """Real comparables (listing + finished analysis) for the median.

    Without them the real scorer returns `score=None` and no alert goes out.
    They are one day apart so flow tests also cover the coverage query.
    """
    for i, preco in enumerate(precos):
        quando = utcnow() - timedelta(days=i + 1)
        comp = make_listing(session, search, price=preco, first_seen_at=quando, last_seen_at=quando)
        session.add(
            Analysis(
                listing_id=comp.id,
                trigger="new",
                status="done",
                profile_key=profile_key,
                is_product=True,
                variant_key=variante,
                condition="bom",
                confidence=1.0,
                score_version=SCORE_VERSION,
            )
        )
    session.flush()


def make_worker(sf, cfg, client=None, pool=None, gate_de=None, **cfg_over):
    """Worker with fake client and pool; `fake_time[0]` is its clock."""
    fake_time = [1000.0]
    worker = Worker(
        sf,
        replace(cfg, full_sweep_hour=0, **cfg_over),
        client=client or FakeWallapopClient(pages=[[]]),
        pool=pool or FakePool([]),
        clock=lambda: fake_time[0],
        gate=gate_de(fake_time) if gate_de else None,
    )
    return worker, fake_time


def make_duas_buscas(s):
    azarada = make_search(s, name="azarada", api_params='{"keywords": "azarada"}')
    outra = make_search(s, name="outra", api_params='{"keywords": "outra"}')
    return azarada.id, outra.id


def make_unsaved_analysis(anuncio) -> Analysis:
    """An analysis that would alert, not added to the session."""
    return Analysis(
        listing_id=anuncio.id,
        trigger="new",
        score=85,
        verdict="otimo preco",
        extracted=json.dumps({}),
        risk_flags="[]",
    )
