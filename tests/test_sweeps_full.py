from app.models import Analysis, Listing, Search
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


def test_novo_descoberto_na_completa_entra_na_fila(sf, cfg):
    search_id = _setup(sf, cfg, [item("a")])
    client = FakeWallapopClient(pages=[[item("a"), item("surpresa")]])
    result = run_full_sweep(sf, client, search_id, cfg)
    assert result.new == 1
    with sf() as s:
        pend = s.query(Analysis).filter_by(status="pending").one()
        assert (pend.listing_id, pend.trigger) == ("surpresa", "new")
