"""Fabricas de objetos validos para os testes."""

import itertools
from datetime import timedelta

from app.ai.score import SCORE_VERSION
from app.db import utcnow
from app.models import Analysis, Listing, ListingSearch, Search

_seq = itertools.count(1)


def make_search(session, **kw) -> Search:
    defaults = dict(
        name=f"busca {next(_seq)}",
        url="https://es.wallapop.com/search?keywords=iphone+13+pro",
        # com `is_shippable`: a busca padrao exige envio, como toda busca de
        # eletronico (`Search.exige_envio` e lido daqui)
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
    """Anuncio global; com uma busca, ja nasce vinculado a ela (associacao N:N)."""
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
    """Comparaveis DE VERDADE (anuncio + analise concluida) para a mediana.

    Sem eles o scorer real devolve `score=None` e alerta nenhum sai: a
    estatistica e a unica juiza do preco. Um dia de diferenca entre eles, para
    o teste de fluxo tambem passar pela cobertura quando ela for consultada.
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
