"""One alert per listing across the national and local searches, and distance."""

import json

from app.ai.analyze import PriceDropWork, finish_price_drops
from app.centro import Centro
from app.fila_vendedores import processar_fila_vendedores
from app.models import Listing, ListingSearch, Notification
from app.settings_store import set_setting
from app.sweeps import apply_detail, run_incremental
from app.telegram import enqueue_alert, render_alert
from tests.factories import make_listing, make_search
from tests.fakes import FakeWallapopClient, detail, item, nota_fixa
from tests.test_telegram import _analysis

CENTRO = (40.4168, -3.7038)  # Madrid
A_17_KM = {"lat": 40.3690, "lon": -3.8934}


def _familia(s):
    nacional = make_search(s, price_drop_pct=10)
    local = make_search(s, origem_id=nacional.id, price_drop_pct=10)
    anuncio = make_listing(s, nacional, price=500.0)
    analise = _analysis(anuncio)
    s.add(analise)
    s.flush()
    return nacional, local, anuncio, analise


def _donas(s):
    return sorted(n.search_id for n in s.query(Notification).all())


def _avisa(s, anuncio, analise, busca, status="sent"):
    enqueue_alert(s, anuncio, analise, "new", busca)
    s.flush()
    linha = s.query(Notification).filter_by(search_id=busca.id).one()
    linha.status = status
    s.flush()
    return linha


def test_a_local_nao_repete_o_que_a_nacional_avisou(sf):
    with sf() as s:
        nacional, local, anuncio, analise = _familia(s)
        _avisa(s, anuncio, analise, nacional)
        enqueue_alert(s, anuncio, analise, "new", local)
        s.flush()
        assert _donas(s) == [nacional.id]


def test_a_nacional_nao_repete_o_que_a_local_tem_na_fila(sf):
    with sf() as s:
        nacional, local, anuncio, analise = _familia(s)
        enqueue_alert(s, anuncio, analise, "new", local)
        enqueue_alert(s, anuncio, analise, "new", nacional)
        s.flush()
        assert _donas(s) == [local.id]


def test_linha_falhada_ou_filtrada_da_irma_nao_bloqueia(sf):
    for status in ("failed", "filtered"):
        with sf() as s:
            nacional, local, anuncio, analise = _familia(s)
            _avisa(s, anuncio, analise, nacional, status=status)
            enqueue_alert(s, anuncio, analise, "new", local)
            s.flush()
            assert _donas(s) == sorted([nacional.id, local.id])
            s.rollback()


def test_buscas_sem_parentesco_seguem_avisando_as_duas(sf):
    with sf() as s:
        a, b = make_search(s), make_search(s)
        anuncio = make_listing(s, a)
        analise = _analysis(anuncio)
        s.add(analise)
        enqueue_alert(s, anuncio, analise, "new", a)
        enqueue_alert(s, anuncio, analise, "new", b)
        s.flush()
        assert _donas(s) == sorted([a.id, b.id])


def test_dona_arquivada_so_libera_a_irma_com_queda_de_preco(sf):
    with sf() as s:
        nacional, local, anuncio, analise = _familia(s)
        _avisa(s, anuncio, analise, nacional)
        nacional.active, nacional.archived = False, True
        anuncio.price = 480.0  # 4%: below the search's drop threshold
        enqueue_alert(s, anuncio, analise, "price_drop", local)
        s.flush()
        assert _donas(s) == [nacional.id]
        anuncio.price = 440.0  # 12%
        enqueue_alert(s, anuncio, analise, "price_drop", local)
        s.flush()
        assert _donas(s) == sorted([nacional.id, local.id])


def test_quem_avisou_por_ultimo_fica_dono(sf):
    """Once the sibling takes over (owner paused), the old one does not alert again."""
    with sf() as s:
        nacional, local, anuncio, analise = _familia(s)
        antiga = _avisa(s, anuncio, analise, nacional)
        nacional.active = False
        anuncio.price = 400.0
        _avisa(s, anuncio, analise, local)
        nacional.active = True
        anuncio.price = 300.0
        enqueue_alert(s, anuncio, analise, "price_drop", nacional, realert=True)
        s.flush()
        assert antiga.status == "sent"
        enqueue_alert(s, anuncio, analise, "price_drop", local, realert=True)
        s.flush()
        assert s.query(Notification).filter_by(search_id=local.id).one().price_at == 300.0


def test_queda_de_preco_realerta_so_pela_dona(sf, cfg):
    with sf() as s:
        nacional, local, anuncio, analise = _familia(s)
        anuncio_id = anuncio.id
        s.add(ListingSearch(listing_id=anuncio.id, search_id=local.id))
        analise.status = "done"
        _avisa(s, anuncio, analise, local)
        anuncio.price = 300.0
        local_id = local.id
        s.commit()
    finish_price_drops(sf, cfg, [PriceDropWork(anuncio_id, 500.0)], pontuar=nota_fixa(90))
    with sf() as s:
        linhas = s.query(Notification).all()
        assert [(n.search_id, n.price_at) for n in linhas] == [(local_id, 300.0)]


# ------------------------------------------------------------------ distance


def test_varredura_guarda_coordenada_de_qualquer_anuncio(sf, cfg):
    with sf() as s:
        search_id = make_search(s).id
        s.commit()
    run_incremental(
        sf, FakeWallapopClient(pages=[[item("a", coordenadas=A_17_KM)]]), search_id, cfg
    )
    with sf() as s:
        anuncio = s.get(Listing, "a")
        assert json.loads(anuncio.attrs) == A_17_KM
        # the detail does not erase the coordinate the search brought
        apply_detail(anuncio, detail("a"))
        assert json.loads(anuncio.attrs)["lat"] == A_17_KM["lat"]


def test_anuncio_ja_conhecido_ganha_a_coordenada_quando_reaparece(sf, cfg):
    with sf() as s:
        busca = make_search(s)
        anuncio_id = make_listing(s, busca).id
        search_id = busca.id
        s.commit()
    run_incremental(
        sf, FakeWallapopClient(pages=[[item(anuncio_id, coordenadas=A_17_KM)]]), search_id, cfg
    )
    with sf() as s:
        assert json.loads(s.get(Listing, anuncio_id).attrs) == A_17_KM


def test_alerta_diz_a_distancia_ate_o_centro_do_dono(sf):
    with sf() as s:
        set_setting(s, "center_lat", str(CENTRO[0]))
        set_setting(s, "center_lon", str(CENTRO[1]))
        busca = make_search(s)
        anuncio = make_listing(s, busca, attrs=json.dumps(A_17_KM))
        analise = _analysis(anuncio)
        s.add(analise)
        enqueue_alert(s, anuncio, analise, "new", busca)
        s.flush()
        assert "📍 a 17 km: dá para ver pessoalmente" in s.query(Notification).one().text


def test_distancia_sobrevive_a_espera_pelo_vendedor(sf):
    with sf() as s:
        set_setting(s, "center_lat", str(CENTRO[0]))
        set_setting(s, "center_lon", str(CENTRO[1]))
        busca = make_search(s)
        anuncio = make_listing(s, busca, attrs=json.dumps(A_17_KM), seller_id="u1")
        analise = _analysis(anuncio, status="done")
        s.add(analise)
        enqueue_alert(s, anuncio, analise, "new", busca)
        s.flush()
        linha = s.query(Notification).one()
        assert linha.status == "waiting_seller"
        prazo = linha.seller_deadline_at
        s.commit()
    processar_fila_vendedores(
        sf,
        FakeWallapopClient(
            sellers={"u1": {"registrado_em_ms": 1_500_000_000_000, "tipo": "normal", "raw": {}}}
        ),
        agora=prazo,
    )
    with sf() as s:
        linha = s.query(Notification).one()
        assert linha.status == "pending"
        assert "📍 a 17 km" in linha.text


def test_alerta_sem_coordenada_ou_sem_centro_nao_inventa_distancia(sf):
    with sf() as s:
        busca = make_search(s)
        com = make_listing(s, busca, attrs=json.dumps(A_17_KM))
        sem = make_listing(s, busca)
        assert "km" not in render_alert(com, _analysis(com), "new", busca)
        assert "km" not in render_alert(
            sem, _analysis(sem), "new", busca, centro=Centro("", *CENTRO)
        )
