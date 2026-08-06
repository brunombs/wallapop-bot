from app.models import Analysis, Listing, ListingSearch, Search
from app.sweeps import run_baseline, run_full_sweep
from tests.factories import make_search
from tests.fakes import FakeWallapopClient, item


def _setup(sf, cfg, baseline_items):
    with sf() as s:
        search_id = make_search(s, baseline_done=False).id
        s.commit()
    run_baseline(sf, FakeWallapopClient(pages=[baseline_items]), search_id, cfg)
    return search_id


def test_queda_de_preco_enfileira_reanalise(sf, cfg):
    search_id = _setup(sf, cfg, [item("a", price=300.0), item("b", price=300.0)])
    client = FakeWallapopClient(
        pages=[[item("a", price=240.0), item("b", price=295.0)]])
    result = run_full_sweep(sf, client, search_id, cfg)
    assert result.drops == 1  # queda de 20% sim, queda de 1.6% nao
    with sf() as s:
        pend = s.query(Analysis).filter_by(status="pending").all()
        assert [(a.listing_id, a.trigger, a.price_at) for a in pend] == [
            ("a", "price_drop", 240.0)]


def test_sumidos_viram_gone_somente_com_varredura_completa(sf, cfg):
    search_id = _setup(sf, cfg, [item("a"), item("b"), item("c")])
    client = FakeWallapopClient(pages=[[item("a")]])
    result = run_full_sweep(sf, client, search_id, cfg)
    assert result.completed is True
    assert result.gone == 2
    with sf() as s:
        assert s.get(Listing, "b").status == "gone"
        assert s.get(Listing, "c").status == "gone"
        assert s.get(Listing, "a").status == "active"
        assert s.get(Search, search_id).last_full_sweep_at is not None


def test_varredura_truncada_nao_marca_gone(sf, cfg):
    small = type(cfg)(**{**cfg.__dict__, "max_pages": 1})
    search_id = _setup(sf, cfg, [item("a"), item("b")])
    client = FakeWallapopClient(pages=[[item("a")], [item("b")]])
    result = run_full_sweep(sf, client, search_id, small)
    assert result.completed is False
    assert result.gone == 0
    with sf() as s:
        assert s.get(Listing, "b").status == "active"


def test_gone_espera_todas_as_buscas_que_vinculam_o_anuncio(sf, cfg):
    """Anuncio coberto por duas buscas so morre quando some das duas."""
    with sf() as s:
        id_a = make_search(s, name="busca A", baseline_done=False).id
        id_b = make_search(s, name="busca B", baseline_done=False).id
        s.commit()
    pagina = [item("x")]
    run_baseline(sf, FakeWallapopClient(pages=[pagina]), id_a, cfg)
    run_baseline(sf, FakeWallapopClient(pages=[pagina]), id_b, cfg)
    with sf() as s:
        assert s.query(ListingSearch).filter_by(listing_id="x").count() == 2
    # a B varre tudo e encontra o anuncio: e essa varredura que a cobertura da
    # B tem que provar quando a A perguntar
    run_full_sweep(sf, FakeWallapopClient(pages=[pagina]), id_b, cfg)

    # a A varre tudo e nao acha mais o anuncio, mas a B ainda o cobre
    vazia = run_full_sweep(sf, FakeWallapopClient(pages=[[]]), id_a, cfg)
    assert (vazia.completed, vazia.gone) == (True, 0)
    with sf() as s:
        assert s.get(Listing, "x").status == "active"

    # agora a B tambem varre tudo sem encontrar: ai sim o anuncio morre
    vazia_b = run_full_sweep(sf, FakeWallapopClient(pages=[[]]), id_b, cfg)
    assert vazia_b.gone == 1
    with sf() as s:
        assert s.get(Listing, "x").status == "gone"


def test_busca_pausada_nao_segura_o_gone(sf, cfg):
    with sf() as s:
        id_a = make_search(s, name="busca A", baseline_done=False).id
        pausada = make_search(s, name="busca pausada", baseline_done=False)
        id_pausada = pausada.id
        s.commit()
    pagina = [item("x")]
    run_baseline(sf, FakeWallapopClient(pages=[pagina]), id_a, cfg)
    run_baseline(sf, FakeWallapopClient(pages=[pagina]), id_pausada, cfg)
    with sf() as s:
        s.get(Search, id_pausada).active = False
        s.commit()
    result = run_full_sweep(sf, FakeWallapopClient(pages=[[]]), id_a, cfg)
    assert result.gone == 1
    with sf() as s:
        assert s.get(Listing, "x").status == "gone"


def test_novo_descoberto_na_completa_entra_na_fila(sf, cfg):
    search_id = _setup(sf, cfg, [item("a")])
    client = FakeWallapopClient(pages=[[item("a"), item("surpresa")]])
    result = run_full_sweep(sf, client, search_id, cfg)
    assert result.new == 1
    with sf() as s:
        pend = s.query(Analysis).filter_by(status="pending").one()
        assert (pend.listing_id, pend.trigger) == ("surpresa", "new")
