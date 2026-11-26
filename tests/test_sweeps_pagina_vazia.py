"""Com `distance_in_km` a API devolve pagina vazia NO MEIO, ainda com `next_page`.

Medido ao vivo em 26/11/2026 (raio de 60 km: paginas com 2, 1, 0 e 1 itens).
Fim de varredura e a falta de `next_page`, nunca a pagina vazia.
"""
from app.models import Listing, Search
from app.sweeps import run_baseline, run_full_sweep, run_incremental
from tests.factories import make_search
from tests.fakes import FakeWallapopClient, item


def _busca(sf, **kw) -> int:
    with sf() as s:
        search_id = make_search(s, **kw).id
        s.commit()
    return search_id


def test_baseline_atravessa_pagina_vazia(sf, cfg):
    search_id = _busca(sf, baseline_done=False)
    client = FakeWallapopClient(pages=[[item("a")], [], [item("b")]])
    run_baseline(sf, client, search_id, cfg)
    with sf() as s:
        assert s.get(Listing, "b") is not None


def test_varredura_completa_nao_mata_o_que_vem_depois_da_pagina_vazia(sf, cfg):
    search_id = _busca(sf, baseline_done=False)
    run_baseline(sf, FakeWallapopClient(pages=[[item("a"), item("b")]]),
                 search_id, cfg)
    client = FakeWallapopClient(pages=[[item("a")], [], [item("b")]])
    result = run_full_sweep(sf, client, search_id, cfg)
    assert result.gone == 0
    with sf() as s:
        assert s.get(Listing, "b").status == "active"


def test_incremental_atravessa_pagina_vazia(sf, cfg):
    search_id = _busca(sf)
    client = FakeWallapopClient(pages=[[item("a")], [], [item("b")]])
    novos = run_incremental(sf, client, search_id, cfg)
    assert novos == ["a", "b"]
    with sf() as s:
        assert s.get(Search, search_id).incremental_sweep_cursor is None
