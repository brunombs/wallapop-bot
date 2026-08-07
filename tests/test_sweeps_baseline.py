from app.models import Analysis, Listing, Notification, PricePoint, Search
from app.sweeps import run_baseline, upsert_listing
from tests.factories import make_search
from tests.fakes import FakeWallapopClient, item


def test_baseline_salva_tudo_sem_notificar(sf, cfg):
    with sf() as s:
        search = make_search(s, baseline_done=False)
        s.commit()
        search_id = search.id
    client = FakeWallapopClient(pages=[[item("a1"), item("a2")], [item("a3")]])
    result = run_baseline(sf, client, search_id, cfg)
    assert (result.pages, result.new, result.completed) == (2, 3, True)
    with sf() as s:
        assert s.query(Listing).count() == 3
        assert s.query(PricePoint).count() == 3
        assert s.query(Analysis).count() == 0
        assert s.query(Notification).count() == 0
        assert s.get(Search, search_id).baseline_done is True
        lst = s.get(Listing, "a1")
        assert lst.web_url == "https://es.wallapop.com/item/slug-a1"


def test_baseline_e_idempotente(sf, cfg):
    with sf() as s:
        search_id = make_search(s, baseline_done=False).id
        s.commit()
    client = FakeWallapopClient(pages=[[item("a1"), item("a2")]])
    run_baseline(sf, client, search_id, cfg)
    client2 = FakeWallapopClient(pages=[[item("a1"), item("a2")]])
    result = run_baseline(sf, client2, search_id, cfg)
    assert result.new == 0
    with sf() as s:
        assert s.query(Listing).count() == 2
        assert s.query(PricePoint).count() == 2  # preco igual nao duplica ponto


def test_baseline_respeita_max_pages(sf, cfg):
    small = type(cfg)(**{**cfg.__dict__, "max_pages": 1})
    with sf() as s:
        search_id = make_search(s, baseline_done=False).id
        s.commit()
    client = FakeWallapopClient(pages=[[item("a1")], [item("a2")]])
    result = run_baseline(sf, client, search_id, small)
    assert result.pages == 1
    assert result.completed is False


def test_upsert_registra_mudanca_de_preco_e_reaparecimento(sf):
    with sf() as s:
        search = make_search(s)
        upsert_listing(s, search, item("z1", price=300.0))
        s.commit()
        listing, created, prev, vinculo_novo = upsert_listing(
            s, search, item("z1", price=250.0))
        assert (created, prev, vinculo_novo) == (False, 300.0, False)
        assert listing.price == 250.0
        listing.status = "gone"
        s.flush()
        listing, _, _, _ = upsert_listing(s, search, item("z1", price=250.0))
        assert listing.status == "active"
        s.commit()
        assert s.query(PricePoint).filter_by(listing_id="z1").count() == 2


def test_upsert_detecta_queda_de_um_centavo(sf):
    with sf() as s:
        search = make_search(s)
        upsert_listing(s, search, item("c1", price=250.0))
        s.commit()
        listing, created, prev, _vinculo = upsert_listing(
            s, search, item("c1", price=249.99))
        assert (created, prev) == (False, 250.0)
        assert listing.price == 249.99
        s.commit()
        assert s.query(PricePoint).filter_by(listing_id="c1").count() == 2


def test_heartbeat_bate_a_cada_pagina(sf, cfg):
    with sf() as s:
        search_id = make_search(s, baseline_done=False).id
        s.commit()
    client = FakeWallapopClient(pages=[[item("a")], [item("b")]])
    batidas = []
    run_baseline(sf, client, search_id, cfg, heartbeat=lambda: batidas.append(1))
    assert len(batidas) == 2


def test_baseline_truncada_nao_se_declara_pronta(sf, cfg):
    """Baseline que fecha na metade entrega o resto do acervo a completa como
    anuncio NOVO, e o acervo velho vira enxurrada de alerta: e exatamente o
    que a baseline silenciosa existe para evitar."""
    uma_pagina = type(cfg)(**{**cfg.__dict__, "max_pages": 1})
    with sf() as s:
        search_id = make_search(s, baseline_done=False).id
        s.commit()
    paginas = [[item("a")], [item("b")]]
    result = run_baseline(sf, FakeWallapopClient(pages=paginas), search_id,
                          uma_pagina)
    assert result.completed is False
    with sf() as s:
        busca = s.get(Search, search_id)
        assert busca.baseline_done is False
        assert busca.full_sweep_cursor is not None


def test_baseline_retoma_do_cursor_e_so_ai_fecha(sf, cfg):
    uma_pagina = type(cfg)(**{**cfg.__dict__, "max_pages": 1})
    with sf() as s:
        search_id = make_search(s, baseline_done=False).id
        s.commit()
    paginas = [[item("a")], [item("b")]]
    run_baseline(sf, FakeWallapopClient(pages=paginas), search_id, uma_pagina)
    segunda = FakeWallapopClient(pages=paginas)
    result = run_baseline(sf, segunda, search_id, uma_pagina)
    assert [c["next_page"] for c in segunda.search_calls] == ["1"]
    assert result.completed is True
    with sf() as s:
        busca = s.get(Search, search_id)
        assert busca.baseline_done is True
        assert busca.full_sweep_cursor is None
        assert s.get(Listing, "b") is not None
