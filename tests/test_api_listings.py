import re
import sqlite3
from datetime import datetime, timedelta

from app.api.rotas_anuncios import (
    consulta_de_anuncios,
    pagina_de_anuncios,
    price_svg,
)
from app.db import utcnow
from app.models import (
    Analysis,
    Listing,
    ListingSearch,
    Notification,
    PricePoint,
)
from app.settings_store import set_setting
from app.telegram import TelegramSender
from tests.factories import make_listing, make_search


class _TelegramResponse:
    def json(self):
        return {"ok": True}


class _TelegramHttpFake:
    def __init__(self):
        self.calls = []

    def post(self, url, json=None):
        self.calls.append({"url": url, "json": json})
        return _TelegramResponse()


def _seed(app):
    with app.state.sf() as s:
        search = make_search(s, name="iphones")
        good = make_listing(
            s,
            search,
            id="bom1",
            title="iPhone 13 Pro barato",
            price=200.0,
            description="impecable con caja",
        )
        s.add(
            Analysis(
                listing_id=good.id,
                trigger="new",
                status="done",
                score=88,
                verdict="muito abaixo da mediana",
            )
        )
        cheap = make_listing(s, search, id="caro1", title="iPhone 13 Pro caro", price=500.0)
        s.add(
            Analysis(
                listing_id=cheap.id, trigger="new", status="done", score=30, verdict="preco alto"
            )
        )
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
    assert "queda de preço" in page.text


def test_filtro_por_score_minimo(web):
    client, app = web
    _seed(app)
    page = client.get("/listings?min_score=70")
    assert "iPhone 13 Pro barato" in page.text
    assert "iPhone 13 Pro caro" not in page.text


def test_listagem_por_busca_usa_a_associacao(web):
    client, app = web
    with app.state.sf() as s:
        busca_a = make_search(s, name="busca A")
        busca_b = make_search(s, name="busca B")
        compartilhado = make_listing(s, busca_a, id="compartilhado", title="iPhone compartilhado")
        make_listing(s, busca_a, id="soA", title="iPhone so da A")
        s.add(ListingSearch(listing_id=compartilhado.id, search_id=busca_b.id))
        s.commit()
        id_b = busca_b.id
    page = client.get(f"/listings?search_id={id_b}")
    assert page.status_code == 200
    assert "iPhone compartilhado" in page.text
    assert "iPhone so da A" not in page.text


def test_detalhe_mostra_analise_e_descartar_tira_o_anuncio(web):
    client, app = web
    _seed(app)
    page = client.get("/listings/bom1")
    assert page.status_code == 200
    assert "impecable con caja" in page.text
    assert "muito abaixo da mediana" in page.text
    assert "polyline" in page.text  # chart with 2+ points
    resp = client.post("/listings/bom1/discard", follow_redirects=False)
    assert resp.status_code == 303
    with app.state.sf() as s:
        assert s.get(Listing, "bom1").discarded is True


def test_descartar_cancela_notificacao_pendente_antes_do_envio(web):
    client, app = web
    _seed(app)
    with app.state.sf() as s:
        set_setting(s, "telegram_token", "token-de-teste")
        s.add(
            Notification(
                listing_id="bom1", chat_id="chat-de-teste", reason="new", text="alerta pendente"
            )
        )
        s.commit()

    resp = client.post("/listings/bom1/discard", follow_redirects=False)

    http = _TelegramHttpFake()
    sender = TelegramSender(app.state.sf, http=http, sleep=lambda _s: None)
    assert resp.status_code == 303
    assert sender.step() == 0
    assert http.calls == []
    with app.state.sf() as s:
        assert s.query(Notification).filter_by(listing_id="bom1", status="pending").count() == 0


def test_grafico_de_preco_so_aparece_com_dois_pontos():
    points = [(datetime(2026, 7, 1), 300.0), (datetime(2026, 7, 2), 250.0)]
    svg = price_svg(points)
    assert svg.startswith("<svg") and "polyline" in svg
    assert price_svg(points[:1]) == ""


def test_descartar_anuncio_inexistente_redireciona(web):
    client, _app = web
    resp = client.post("/listings/nao-existe/discard", follow_redirects=False)
    assert resp.status_code == 303


# ---------------------------------------------------------------- filters and badges


def _titulos(page):
    return re.findall(r'class="a-titulo" href="/listings/[^"]+">([^<]+)<', page.text)


def _antigo(s, search, dias, **kw):
    """Listing seen `dias` days ago."""
    quando = utcnow() - timedelta(days=dias, minutes=1)
    return make_listing(s, search, first_seen_at=quando, **kw)


def test_periodo_padrao_e_7_dias_e_cada_opcao_filtra(web):
    client, app = web
    with app.state.sf() as s:
        busca = make_search(s)
        _antigo(s, busca, 1, title="de ontem")
        _antigo(s, busca, 10, title="de 10 dias")
        _antigo(s, busca, 20, title="de 20 dias")
        _antigo(s, busca, 90, title="de 90 dias")
        s.commit()
    assert _titulos(client.get("/listings")) == ["de ontem"]
    assert _titulos(client.get("/listings?dias=7")) == ["de ontem"]
    assert _titulos(client.get("/listings?dias=15")) == ["de ontem", "de 10 dias"]
    assert _titulos(client.get("/listings?dias=30")) == ["de ontem", "de 10 dias", "de 20 dias"]
    assert _titulos(client.get("/listings?dias=0")) == [
        "de ontem",
        "de 10 dias",
        "de 20 dias",
        "de 90 dias",
    ]


def test_dias_e_pagina_invalidos_caem_no_padrao_sem_erro(web):
    client, app = web
    with app.state.sf() as s:
        busca = make_search(s)
        _antigo(s, busca, 1, title="recente")
        _antigo(s, busca, 20, title="velho")
        s.commit()
    for url in (
        "/listings?dias=abc",
        "/listings?dias=-3",
        "/listings?dias=9",
        "/listings?dias=",
        "/listings?pagina=xx",
        "/listings?pagina=-1",
        "/listings?min_score=zz",
        "/listings?search_id=x&status=nada",
    ):
        page = client.get(url)
        assert page.status_code == 200, url
        assert _titulos(page) == ["recente"], url


def test_periodo_ativo_aparece_marcado(web):
    client, _app = web
    page = client.get("/listings?dias=30")
    assert re.search(r'value="30"\s+checked', page.text)
    assert not re.search(r'value="7"\s+checked', page.text)
    assert re.search(r'value="7"\s+checked', client.get("/listings").text)


def test_filtros_status_texto_nota_e_combinados(web):
    client, app = web
    with app.state.sf() as s:
        busca = make_search(s)
        a = make_listing(s, busca, title="Mac ativo bom", status="active")
        b = make_listing(s, busca, title="Mac vendido bom", status="gone")
        c = make_listing(s, busca, title="Mac ativo fraco", status="active")
        make_listing(s, busca, title="Lixo sem nota", status="active")
        for item, nota in ((a, 90), (b, 90), (c, 20)):
            s.add(Analysis(listing_id=item.id, trigger="new", status="done", score=nota))
        s.commit()
    assert set(_titulos(client.get("/listings?status=active"))) == {
        "Mac ativo bom",
        "Mac ativo fraco",
        "Lixo sem nota",
    }
    assert _titulos(client.get("/listings?status=gone")) == ["Mac vendido bom"]
    assert set(_titulos(client.get("/listings?q=mac"))) == {
        "Mac ativo bom",
        "Mac vendido bom",
        "Mac ativo fraco",
    }
    assert set(_titulos(client.get("/listings?min_score=50"))) == {
        "Mac ativo bom",
        "Mac vendido bom",
    }
    assert _titulos(client.get("/listings?min_score=50&status=active&q=bom")) == ["Mac ativo bom"]
    # '%' in the text is literal, not a wildcard
    assert _titulos(client.get("/listings?q=%25")) == []


def test_nota_e_a_da_ultima_analise_concluida(web):
    client, app = web
    with app.state.sf() as s:
        busca = make_search(s)
        item = make_listing(s, busca, title="Com historico de notas")
        s.add_all(
            [
                Analysis(listing_id=item.id, trigger="new", status="done", score=10),
                Analysis(listing_id=item.id, trigger="price_drop", status="done", score=77),
                Analysis(listing_id=item.id, trigger="price_drop", status="pending"),
                Analysis(listing_id=item.id, trigger="price_drop", status="failed", score=99),
            ]
        )
        s.commit()
        linhas, _ = pagina_de_anuncios(s, dias=7)
        assert [(r.title, r.score) for r in linhas] == [("Com historico de notas", 77)]
        # the minimum score uses the same score: 77 passes at 70 and not at 80
        assert len(pagina_de_anuncios(s, min_score=70)[0]) == 1
        assert pagina_de_anuncios(s, min_score=80)[0] == []
    page = client.get("/listings")
    assert ">77<" in page.text and ">99<" not in page.text


def test_sem_analise_mostra_sem_nota(web):
    client, app = web
    with app.state.sf() as s:
        make_listing(s, make_search(s), title="Virgem")
        s.commit()
    assert "sem nota" in client.get("/listings").text


def test_queda_de_preco_so_com_dois_pontos_de_historico(web):
    _client, app = web
    with app.state.sf() as s:
        busca = make_search(s)
        um = make_listing(s, busca, title="Um preco so")
        dois = make_listing(s, busca, title="Dois precos")
        s.add_all(
            [
                PricePoint(listing_id=um.id, price=100.0),
                PricePoint(listing_id=dois.id, price=100.0),
                PricePoint(listing_id=dois.id, price=80.0),
            ]
        )
        s.commit()
        linhas, _ = pagina_de_anuncios(s)
        assert {r.title: r.queda for r in linhas} == {"Um preco so": False, "Dois precos": True}


def test_busca_via_exists_nao_duplica_anuncio_em_varias_buscas(web):
    client, app = web
    with app.state.sf() as s:
        a, b = make_search(s, name="A"), make_search(s, name="B")
        item = make_listing(s, a, title="Em duas buscas")
        s.add(ListingSearch(listing_id=item.id, search_id=b.id))
        make_listing(s, a, title="So na A")
        s.commit()
        id_a, id_b = a.id, b.id
        assert [r.title for r in pagina_de_anuncios(s, search_id=id_b)[0]] == ["Em duas buscas"]
        assert len(pagina_de_anuncios(s, search_id=id_a)[0]) == 2
    assert _titulos(client.get(f"/listings?search_id={id_b}")) == ["Em duas buscas"]


def test_paginacao_usa_a_51a_linha_para_saber_se_ha_proxima(web):
    client, app = web
    with app.state.sf() as s:
        busca = make_search(s)
        agora = utcnow()
        for i in range(51):
            make_listing(
                s, busca, title=f"item numero {i:02d}", first_seen_at=agora - timedelta(minutes=i)
            )
        s.commit()
        linhas, mais = pagina_de_anuncios(s)
        assert len(linhas) == 50 and mais is True
        assert linhas[0].title == "item numero 00"
        linhas2, mais2 = pagina_de_anuncios(s, pagina=1)
        assert [r.title for r in linhas2] == ["item numero 50"]
        assert mais2 is False
    pagina1 = client.get("/listings")
    assert 'rel="next"' in pagina1.text and 'rel="prev"' not in pagina1.text
    assert "50 nesta página" in pagina1.text
    pagina2 = client.get("/listings?pagina=1")
    assert 'rel="prev"' in pagina2.text and "página 2" in pagina2.text
    assert 'rel="next"' not in pagina2.text


def test_exatamente_50_anuncios_nao_tem_proxima(web):
    _client, app = web
    with app.state.sf() as s:
        busca = make_search(s)
        for i in range(50):
            make_listing(s, busca, title=f"x{i}")
        s.commit()
        assert pagina_de_anuncios(s)[1] is False


def test_paginacao_mantem_os_filtros_nos_links(web):
    client, app = web
    with app.state.sf() as s:
        busca = make_search(s)
        for i in range(51):
            make_listing(s, busca, title=f"azul {i}")
        s.commit()
        id_busca = busca.id
    page = client.get(f"/listings?search_id={id_busca}&q=azul&dias=15")
    link = re.search(r'href="([^"]+)" rel="next"', page.text).group(1)
    link = link.replace("&amp;", "&")
    assert f"search_id={id_busca}" in link and "q=azul" in link
    assert "dias=15" in link and "pagina=1" in link


def test_vazio_sugere_periodo_maior(web):
    client, _app = web
    assert "Tente <b>30 dias</b> ou <b>todos</b>" in client.get("/listings").text
    assert "Tente <b>todos</b>" in client.get("/listings?dias=30").text


def test_lista_seleciona_so_colunas_leves(web):
    sql = str(consulta_de_anuncios())
    for pesada in ("raw", "detail_raw", "description", "attrs"):
        assert f"listings.{pesada}" not in sql


def _plano(session, **filtros) -> str:
    sql = str(consulta_de_anuncios(**filtros).compile(compile_kwargs={"literal_binds": True}))
    return " | ".join(
        linha[3] for linha in session.connection().exec_driver_sql("EXPLAIN QUERY PLAN " + sql)
    )


def test_plano_da_lista_usa_os_dois_indices_e_nao_varre_listings(web):
    # Performance regression: without these indexes the list scanned the whole
    # table and the tab hung.
    _client, app = web
    with app.state.sf() as s:
        sem_filtro = _plano(s, dias=0)
        com_nota = _plano(s, dias=0, min_score=70)
        outros = [
            _plano(s, dias=d, **f)
            for d, f in ((7, {}), (30, {"search_id": 1}), (0, {"status": "active", "q": "iphone"}))
        ]
    assert "ix_listings_first_seen" in sem_filtro
    assert "ix_analyses_listing_status_id" in sem_filtro
    assert "ix_analyses_listing_status_id" in com_nota
    for plano in [sem_filtro, com_nota, *outros]:
        assert not re.search(r"SCAN listings(?! USING)", plano), plano


def test_plano_das_ordens_por_nota_e_desconto_usa_o_indice_das_analises(web):
    # Measured on ~150k listings with two analyses each: under 0.2 s per page.
    _client, app = web
    with app.state.sf() as s:
        # These orders read the whole filtered set, but each lookup is indexed.
        for ordem in ("nota", "desconto"):
            assert "ix_analyses_listing_status_id" in _plano(s, dias=0, ordem=ordem)


def test_detalhe_com_analise_mostra_nota_veredito_e_recolhe_o_resto(web):
    client, app = web
    _seed(app)
    page = client.get("/listings/bom1")
    assert page.status_code == 200
    assert 'class="nota grande quente"' in page.text
    assert "muito abaixo da mediana" in page.text
    assert "Abrir no Wallapop" in page.text and "Descartar" in page.text
    for titulo in ("Descrição", "Histórico de preço", "Análises anteriores", "Mais informações"):
        assert f"<summary>{titulo}" in page.text
    # active and without badges: no status shown
    assert "vendido ou removido" not in page.text


def test_detalhe_sem_analise_e_vendido(web):
    client, app = web
    with app.state.sf() as s:
        make_listing(
            s, make_search(s), id="solto", title="Sem analise", status="gone", reserved=True
        )
        s.commit()
    page = client.get("/listings/solto")
    assert page.status_code == 200
    assert "sem nota" in page.text and "Nenhuma análise concluída" in page.text
    assert "vendido ou removido" in page.text and "reservado" in page.text


def test_detalhe_de_anuncio_inexistente_redireciona(web):
    client, _app = web
    resp = client.get("/listings/nao-existe", follow_redirects=False)
    assert resp.status_code == 303


def test_voltar_usa_referer_so_do_proprio_painel(web):
    client, app = web
    _seed(app)
    propria = client.get(
        "/listings/bom1", headers={"referer": "http://testserver/listings?dias=30&q=iphone"}
    )
    assert 'href="/listings?dias=30&amp;q=iphone"' in propria.text
    for referer in ("http://outro-site.example/listings?dias=30", "http://testserver/searches", ""):
        page = client.get("/listings/bom1", headers={"referer": referer})
        assert 'class="voltar" href="/listings"' in page.text, referer


def test_migracao_035_cria_e_desfaz_os_dois_indices(tmp_path):
    from alembic import command

    from app.db import make_engine
    from app.migrate import _cfg

    db = str(tmp_path / "anuncios.db")
    engine = make_engine(db)
    command.upgrade(_cfg(engine), "033")
    with sqlite3.connect(db) as con:
        antes = {r[1] for r in con.execute("pragma index_list(listings)")}
    assert "ix_listings_first_seen" not in antes
    command.upgrade(_cfg(engine), "035")
    with sqlite3.connect(db) as con:
        assert [r[2] for r in con.execute("pragma index_info(ix_listings_first_seen)")] == [
            "first_seen_at"
        ]
        assert [r[2] for r in con.execute("pragma index_info(ix_analyses_listing_status_id)")] == [
            "listing_id",
            "status",
            "id",
        ]
    command.downgrade(_cfg(engine), "033")
    with sqlite3.connect(db) as con:
        nomes = {r[0] for r in con.execute("select name from sqlite_master where type='index'")}
    assert "ix_listings_first_seen" not in nomes
    assert "ix_analyses_listing_status_id" not in nomes


def _anuncios_de_lixo(s, busca):
    """One listing per kind of junk, plus a normal one."""
    from app.models import Seller

    s.add(Seller(id="golpista", veredito="suspeito"))
    s.add(Seller(id="antigo", veredito="ok"))
    busca.teto_eur = 300.0
    make_listing(s, busca, title="Normal", price=250.0, seller_id="antigo")
    make_listing(s, busca, title="Pecas", price=250.0, lixo="vendido para pecas ou conserto")
    make_listing(s, busca, title="So foto", price=250.0, lixo="so a foto ou a caixa")
    make_listing(s, busca, title="Procuro", price=250.0, lixo="anuncio de quem quer comprar")
    make_listing(s, busca, title="Tela", price=250.0, lixo="tela com problema")
    make_listing(s, busca, title="Teclado", price=250.0, lixo="teclado com falha")
    make_listing(s, busca, title="Simbolico", price=1.0)
    make_listing(s, busca, title="Suspeito", price=250.0, seller_id="golpista")
    s.commit()


def test_esconder_lixo_tira_cada_tipo_e_so_ele(web):
    client, app = web
    with app.state.sf() as s:
        _anuncios_de_lixo(s, make_search(s))
    todos = set(_titulos(client.get("/listings")))
    assert todos == {
        "Normal",
        "Pecas",
        "So foto",
        "Procuro",
        "Tela",
        "Teclado",
        "Simbolico",
        "Suspeito",
    }
    pagina = client.get("/listings?sem_lixo=1")
    assert _titulos(pagina) == ["Normal"]
    assert "7 ocultos" in pagina.text
    assert 'name="sem_lixo" value="1" checked' in pagina.text
    assert "ocultos" not in client.get("/listings").text


def test_preco_simbolico_vale_para_o_teto_da_busca_do_anuncio(web):
    client, app = web
    with app.state.sf() as s:
        sem_teto = make_search(s, teto_eur=None)
        make_listing(s, sem_teto, title="Barato sem teto", price=1.0)
        s.commit()
    assert _titulos(client.get("/listings?sem_lixo=1")) == ["Barato sem teto"]


def test_ocultos_respeita_os_outros_filtros(web):
    client, app = web
    with app.state.sf() as s:
        _anuncios_de_lixo(s, make_search(s))
    pagina = client.get("/listings?sem_lixo=1&q=pecas")
    assert _titulos(pagina) == []
    assert "1 ocultos" in pagina.text


def test_motivo_do_anuncio_pelo_texto_e_perfil():
    from app.lixo import motivo_do_anuncio

    assert motivo_do_anuncio("iPhone 13", "se vende para piezas", "iphone")
    assert motivo_do_anuncio("iPhone 13", "pantalla rota", "iphone") == "tela com problema"
    assert motivo_do_anuncio("iPhone 13", "pantalla rota", "generico") is None
    assert motivo_do_anuncio("iPhone 13", "impecable", "iphone") is None
