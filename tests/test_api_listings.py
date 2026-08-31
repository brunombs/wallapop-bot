from datetime import datetime

from app.api.routes import price_svg
from app.db import utcnow
from app.models import (
    Analysis,
    Listing,
    ListingSearch,
    Notification,
    PricePoint,
    Search,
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
        good = make_listing(s, search, id="bom1", title="iPhone 13 Pro barato",
                            price=200.0, description="impecable con caja")
        s.add(Analysis(listing_id=good.id, trigger="new", status="done",
                       score=88, deal_confirmed=True, verdict="muito abaixo da mediana"))
        cheap = make_listing(s, search, id="caro1", title="iPhone 13 Pro caro",
                             price=500.0)
        s.add(Analysis(listing_id=cheap.id, trigger="new", status="done",
                       score=30, deal_confirmed=True, verdict="preco alto"))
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


def test_listagem_por_busca_usa_a_associacao(web):
    client, app = web
    with app.state.sf() as s:
        busca_a = make_search(s, name="busca A")
        busca_b = make_search(s, name="busca B")
        compartilhado = make_listing(s, busca_a, id="compartilhado",
                                     title="iPhone compartilhado")
        make_listing(s, busca_a, id="soA", title="iPhone so da A")
        s.add(ListingSearch(listing_id=compartilhado.id, search_id=busca_b.id))
        s.commit()
        id_b = busca_b.id
    page = client.get(f"/listings?search_id={id_b}")
    assert page.status_code == 200
    assert "iPhone compartilhado" in page.text
    assert "iPhone so da A" not in page.text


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


def test_descartar_cancela_notificacao_pendente_antes_do_envio(web):
    client, app = web
    _seed(app)
    with app.state.sf() as s:
        set_setting(s, "telegram_token", "token-de-teste")
        s.add(Notification(listing_id="bom1", chat_id="chat-de-teste",
                           reason="new", text="alerta pendente"))
        s.commit()

    resp = client.post("/listings/bom1/discard", follow_redirects=False)

    http = _TelegramHttpFake()
    sender = TelegramSender(app.state.sf, http=http, sleep=lambda _s: None)
    assert resp.status_code == 303
    assert sender.step() == 0
    assert http.calls == []
    with app.state.sf() as s:
        assert s.query(Notification).filter_by(
            listing_id="bom1", status="pending").count() == 0


def test_price_svg():
    points = [(datetime(2026, 7, 1), 300.0), (datetime(2026, 7, 2), 250.0)]
    svg = price_svg(points)
    assert svg.startswith("<svg") and "polyline" in svg
    assert price_svg(points[:1]) == ""


def test_descartar_anuncio_inexistente_redireciona(web):
    client, _app = web
    resp = client.post("/listings/nao-existe/discard", follow_redirects=False)
    assert resp.status_code == 303


def test_avaliacao_grava_veredito_observacao_data_e_snapshots_congelados(web):
    client, app = web
    _seed(app)
    with app.state.sf() as s:
        search = s.query(Search).filter_by(name="iphones").one()
        search.min_score = 73
        analysis = s.query(Analysis).filter_by(listing_id="bom1").one()
        analysis.score = 88
        analysis_id = analysis.id
        s.commit()

    antes = utcnow()
    response = client.post(
        "/listings/bom1/evaluate",
        data={"veredito": "boa", "observacao": "Boa margem e estado."},
        follow_redirects=False,
    )
    depois = utcnow()

    assert response.status_code == 303
    with app.state.sf() as s:
        analysis = s.get(Analysis, analysis_id)
        assert analysis.human_verdict == "boa"
        assert analysis.human_note == "Boa margem e estado."
        assert antes <= analysis.evaluated_at <= depois
        assert analysis.evaluation_score == 88
        assert analysis.evaluation_min_score == 73
        assert analysis.score == 88
        assert s.query(Search).filter_by(name="iphones").one().min_score == 73

        # Alteracoes futuras nao podem reescrever retroativamente a decisao.
        analysis.score = 41
        s.query(Search).filter_by(name="iphones").one().min_score = 95
        s.commit()

    with app.state.sf() as s:
        analysis = s.get(Analysis, analysis_id)
        assert analysis.evaluation_score == 88
        assert analysis.evaluation_min_score == 73


def test_fila_de_avaliacao_inclui_nao_avaliado_e_exclui_avaliado(web):
    client, app = web
    with app.state.sf() as s:
        search = make_search(s, name="fila de avaliacao")
        pendente = make_listing(
            s, search, id="avaliar1", title="Produto ainda nao avaliado"
        )
        avaliado = make_listing(
            s, search, id="avaliado1", title="Produto ja avaliado"
        )
        s.add_all([
            Analysis(
                listing_id=pendente.id,
                trigger="new",
                status="done",
                is_product=True,
                score=82,
            ),
            Analysis(
                listing_id=avaliado.id,
                trigger="new",
                status="done",
                is_product=True,
                score=84,
                human_verdict="boa",
            ),
        ])
        s.commit()

    page = client.get("/listings/review")

    assert page.status_code == 200
    assert "Nao avaliados" in page.text
    assert "Produto ainda nao avaliado" in page.text
    assert "Produto ja avaliado" not in page.text
    assert 'href="/listings/avaliar1"' in page.text


def test_fila_abaixo_do_corte_usa_min_score_da_busca_da_analise(web):
    client, app = web
    with app.state.sf() as s:
        search = make_search(s, name="corte 75", min_score=75)
        abaixo = make_listing(
            s, search, id="abaixo1", title="Produto abaixo do corte"
        )
        no_corte = make_listing(
            s, search, id="nocorte1", title="Produto exatamente no corte"
        )
        s.add_all([
            Analysis(
                listing_id=abaixo.id,
                trigger="new",
                status="done",
                is_product=True,
                score=74,
                human_verdict="ruim",
            ),
            Analysis(
                listing_id=no_corte.id,
                trigger="new",
                status="done",
                is_product=True,
                score=75,
                human_verdict="boa",
            ),
        ])
        s.commit()

    page = client.get("/listings/review")

    assert page.status_code == 200
    assert "Abaixo do corte" in page.text
    assert "Produto abaixo do corte" in page.text
    assert "Produto exatamente no corte" not in page.text
    assert "74 / 75" in page.text
    assert 'href="/listings/abaixo1"' in page.text


def test_revisao_nao_lista_como_abaixo_do_corte_quem_o_teto_aprova(web):
    """`/listings/review` usava `score < Search.min_score` em SQL, o que
    contradiz o portão: um anúncio a 100€ num teto de 120€ ALERTA, mesmo com
    score 30, e listá-lo como "abaixo do corte" faria a tela de revisão
    discordar do bot que ela existe para revisar.
    """
    client, app = web
    with app.state.sf() as s:
        search = make_search(s, name="alvo com teto", min_score=70,
                             teto_eur=120)
        make_listing(s, search, id="teto1", price=100.0,
                     title="Produto aprovado pelo teto")
        s.add(Analysis(listing_id="teto1", trigger="new", status="done",
                       is_product=True, score=30,
                       variant_key="iphone_12_pro_128"))
        s.commit()

    page = client.get("/listings/review")

    assert page.status_code == 200
    assert "Nenhuma analise abaixo do corte." in page.text


def test_revisao_ainda_lista_quem_o_portao_de_fato_cala(web):
    """O outro lado, para o teste acima não passar por vacuidade."""
    client, app = web
    with app.state.sf() as s:
        search = make_search(s, name="alvo com teto", min_score=70,
                             teto_eur=120)
        make_listing(s, search, id="caro1", price=900.0,
                     title="Produto acima da banda")
        s.add(Analysis(listing_id="caro1", trigger="new", status="done",
                       is_product=True, score=95,
                       variant_key="iphone_12_pro_128"))
        s.commit()

    page = client.get("/listings/review")

    assert "Produto acima da banda" in page.text
