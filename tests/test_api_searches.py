from app.models import Search
from tests.fakes import FakeWallapopClient, item

URL = "https://es.wallapop.com/search?keywords=iphone+13+pro&min_sale_price=150"


def _create(client, app, url=URL, name="iphone 13 pro"):
    app.state.client_factory = lambda: FakeWallapopClient(
        pages=[[item("x1"), item("x2"), item("x3")]])
    return client.post("/searches", data={
        "name": name, "url": url, "chat_id": "-100555",
        "min_score": "70", "interval_minutes": "5", "price_drop_pct": "10"},
        follow_redirects=False)


def test_criar_busca_valida_na_hora(web):
    client, app = web
    resp = _create(client, app)
    assert resp.status_code == 303
    assert "3%20anuncios" in resp.headers["location"] or "3+anuncios" in resp.headers["location"].replace("%20", "+")
    with app.state.sf() as s:
        search = s.query(Search).one()
        assert search.name == "iphone 13 pro"
        assert search.chat_id == "-100555"
        assert '"keywords"' in search.api_params
        assert search.baseline_done is False
    page = client.get("/searches")
    assert "iphone 13 pro" in page.text


def test_criar_busca_com_url_invalida_nao_cria(web):
    client, app = web
    resp = _create(client, app, url="https://google.com/search?q=x")
    assert resp.status_code == 303
    with app.state.sf() as s:
        assert s.query(Search).count() == 0


def test_acoes_toggle_rebaseline_archive_update(web):
    client, app = web
    _create(client, app)
    with app.state.sf() as s:
        search = s.query(Search).one()
        search.baseline_done = True
        s.commit()
        sid = search.id

    client.post(f"/searches/{sid}/toggle")
    with app.state.sf() as s:
        assert s.get(Search, sid).active is False

    client.post(f"/searches/{sid}/update", data={
        "name": "iphone 13 pro ES", "chat_id": "-100777",
        "min_score": "80", "interval_minutes": "10", "price_drop_pct": "15"})
    with app.state.sf() as s:
        search = s.get(Search, sid)
        assert (search.min_score, search.interval_minutes,
                search.price_drop_pct, search.chat_id) == (80, 10, 15, "-100777")

    client.post(f"/searches/{sid}/rebaseline")
    with app.state.sf() as s:
        assert s.get(Search, sid).baseline_done is False

    client.post(f"/searches/{sid}/archive")
    with app.state.sf() as s:
        search = s.get(Search, sid)
        assert search.archived is True and search.active is False


def test_acao_em_busca_inexistente_redireciona(web):
    client, _app = web
    resp = client.post("/searches/9999/toggle", follow_redirects=False)
    assert resp.status_code == 303


def test_previa_do_cadastro_passa_pela_fila_unica(web):
    """A prévia furava o espacamento: agora ela entra na mesma fila do worker."""
    from app.api.routes import _client
    from app.limites import RequestGate

    client, app = web
    assert isinstance(app.state.gate, RequestGate)
    app.state.client_factory = None

    class _Requisicao:
        pass

    req = _Requisicao()
    req.app = app
    assert _client(req)._gate is app.state.gate
