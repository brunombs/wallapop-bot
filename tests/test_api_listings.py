from datetime import datetime

from app.api.routes import price_svg
from app.models import Analysis, Listing, PricePoint
from tests.factories import make_listing, make_search


def _seed(app):
    with app.state.sf() as s:
        search = make_search(s, name="iphones")
        good = make_listing(s, search, id="bom1", title="iPhone 13 Pro barato",
                            price=200.0, description="impecable con caja")
        s.add(Analysis(listing_id=good.id, trigger="new", status="done",
                       score=88, confirmed=True, summary="muito abaixo da mediana"))
        cheap = make_listing(s, search, id="caro1", title="iPhone 13 Pro caro",
                             price=500.0)
        s.add(Analysis(listing_id=cheap.id, trigger="new", status="done",
                       score=30, confirmed=True, summary="preco alto"))
        s.add(PricePoint(listing_id=good.id, price=250.0))
        s.add(PricePoint(listing_id=good.id, price=200.0))
        s.commit()
        return search.id


def test_lista_mostra_titulo_score_e_badge_de_queda(web):
    client, app = web
    _seed(app)
    page = client.get("/listings")
    assert page.status_code == 200
    assert "iPhone 13 Pro barato" in page.text
    assert "88" in page.text
    assert "queda de preco" in page.text


def test_filtro_por_score_minimo(web):
    client, app = web
    _seed(app)
    page = client.get("/listings?min_score=70")
    assert "iPhone 13 Pro barato" in page.text
    assert "iPhone 13 Pro caro" not in page.text


def test_detalhe_e_descartar(web):
    client, app = web
    _seed(app)
    page = client.get("/listings/bom1")
    assert page.status_code == 200
    assert "impecable con caja" in page.text
    assert "muito abaixo da mediana" in page.text
    assert "polyline" in page.text  # grafico com 2+ pontos
    resp = client.post("/listings/bom1/discard", follow_redirects=False)
    assert resp.status_code == 303
    with app.state.sf() as s:
        assert s.get(Listing, "bom1").discarded is True


def test_price_svg():
    points = [(datetime(2026, 7, 1), 300.0), (datetime(2026, 7, 2), 250.0)]
    svg = price_svg(points)
    assert svg.startswith("<svg") and "polyline" in svg
    assert price_svg(points[:1]) == ""


def test_descartar_anuncio_inexistente_redireciona(web):
    client, _app = web
    resp = client.post("/listings/nao-existe/discard", follow_redirects=False)
    assert resp.status_code == 303
