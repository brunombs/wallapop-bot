from app.models import Search
from tests.factories import make_search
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


def test_busca_nova_nasce_sem_teto_e_sem_lista_de_variantes(sf):
    """O padrão das três colunas É o comportamento de antes da spec."""
    with sf() as s:
        busca = make_search(s)
        s.commit()
        assert busca.teto_eur is None
        assert busca.margem_pct == 25
        assert busca.variantes_permitidas == ""


def test_criar_busca_com_url_invalida_nao_cria(web):
    client, app = web
    resp = _create(client, app, url="https://google.com/search?q=x")
    assert resp.status_code == 303
    with app.state.sf() as s:
        assert s.query(Search).count() == 0


def test_criar_busca_trava_intervalo_fora_da_faixa_segura(web):
    client, app = web
    app.state.client_factory = lambda: FakeWallapopClient(pages=[[item("x1")]])

    client.post("/searches", data={
        "name": "intervalo ruim", "url": URL, "chat_id": "",
        "min_score": "70", "interval_minutes": "0", "price_drop_pct": "10",
    })

    with app.state.sf() as s:
        assert s.query(Search).one().interval_minutes == 1


def test_criar_busca_trava_score_na_escala_de_zero_a_cem(web):
    client, app = web
    app.state.client_factory = lambda: FakeWallapopClient(pages=[[item("x1")]])

    client.post("/searches", data={
        "name": "score ruim", "url": URL, "chat_id": "",
        "min_score": "-1", "interval_minutes": "5", "price_drop_pct": "10",
    })

    with app.state.sf() as s:
        assert s.query(Search).one().min_score == 0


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


def test_editar_busca_trava_intervalo_que_estouraria_o_agendador(web):
    client, app = web
    _create(client, app)
    with app.state.sf() as s:
        sid = s.query(Search).one().id

    client.post(f"/searches/{sid}/update", data={
        "name": "intervalo enorme", "chat_id": "", "min_score": "70",
        "interval_minutes": str(2**63 - 1), "price_drop_pct": "10",
    })

    with app.state.sf() as s:
        assert s.get(Search, sid).interval_minutes == 525_600


def test_editar_busca_trava_score_na_escala_de_zero_a_cem(web):
    client, app = web
    _create(client, app)
    with app.state.sf() as s:
        sid = s.query(Search).one().id

    client.post(f"/searches/{sid}/update", data={
        "name": "score enorme", "chat_id": "", "min_score": "101",
        "interval_minutes": "5", "price_drop_pct": "10",
    })

    with app.state.sf() as s:
        assert s.get(Search, sid).min_score == 100


def test_acao_em_busca_inexistente_redireciona(web):
    client, _app = web
    resp = client.post("/searches/9999/toggle", follow_redirects=False)
    assert resp.status_code == 303


# --------------------------------------------- seletor de perfil (T1.21) ---
#
# Ate aqui o formulario de busca nao tinha campo nenhum de tipo de produto:
# toda busca nascia "generico" e os outros cinco perfis de codigo ficavam
# inalcancaveis em producao (ver preocupacao #1 do relatorio da T1.12, e o
# item designado a esta tarefa no ledger).

def test_pagina_de_buscas_mostra_o_seletor_de_perfil(web):
    client, _app = web
    page = client.get("/searches")
    assert 'name="profile_key"' in page.text
    assert 'value="iphone"' in page.text
    assert 'value="macbook"' in page.text


def test_pagina_de_buscas_avisa_que_notificar_acervo_ainda_nao_tem_efeito(web):
    client, _app = web
    page = client.get("/searches")
    assert "sem efeito ate o fluxo de acervo existir" in page.text


def test_criar_busca_com_perfil_grava_profile_key(web):
    client, app = web
    app.state.client_factory = lambda: FakeWallapopClient(
        pages=[[item("y1")]])
    resp = client.post("/searches", data={
        "name": "macbooks", "url": URL, "chat_id": "-100555",
        "min_score": "70", "interval_minutes": "5", "price_drop_pct": "10",
        "profile_key": "macbook"}, follow_redirects=False)
    assert resp.status_code == 303
    with app.state.sf() as s:
        search = s.query(Search).one()
        assert search.profile_key == "macbook"


def test_criar_busca_com_perfil_desconhecido_nao_cria(web):
    client, app = web
    app.state.client_factory = lambda: FakeWallapopClient(
        pages=[[item("y1")]])
    resp = client.post("/searches", data={
        "name": "x", "url": URL, "chat_id": "-100555",
        "min_score": "70", "interval_minutes": "5", "price_drop_pct": "10",
        "profile_key": "nao_existe"}, follow_redirects=False)
    assert resp.status_code == 303
    with app.state.sf() as s:
        assert s.query(Search).count() == 0


def test_editar_busca_troca_o_perfil(web):
    client, app = web
    _create(client, app)
    with app.state.sf() as s:
        search = s.query(Search).one()
        search.baseline_done = True
        s.commit()
        sid = search.id

    client.post(f"/searches/{sid}/update", data={
        "name": "iphone 13 pro ES", "chat_id": "-100777",
        "min_score": "80", "interval_minutes": "10", "price_drop_pct": "15",
        "profile_key": "iphone"})
    with app.state.sf() as s:
        assert s.get(Search, sid).profile_key == "iphone"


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
