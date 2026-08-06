"""Fabricas de objetos validos para os testes."""
import itertools

from app.models import Listing, ListingSearch, Search

_seq = itertools.count(1)


def make_search(session, **kw) -> Search:
    defaults = dict(
        name=f"busca {next(_seq)}",
        url="https://es.wallapop.com/search?keywords=iphone+13+pro",
        api_params='{"keywords": "iphone 13 pro", "source": "search_box", '
                   '"latitude": "40.4168", "longitude": "-3.7038"}',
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
        model_key="apple iphone 13 pro|128gb",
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
