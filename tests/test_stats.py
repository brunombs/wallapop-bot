from app.ai.stats import Stats, comparables, model_key_heuristic
from tests.factories import make_listing, make_search


def test_heuristica_prefere_atributos():
    key = model_key_heuristic("movil apple",
                              {"brand": "Apple", "model": "iPhone 13 Pro",
                               "storage_capacity": "128 GB"})
    assert key == "apple iphone 13 pro|128gb"


def test_heuristica_regex_no_titulo():
    assert model_key_heuristic("Iphone 13 pro 256gb impecable", {}) == "iphone 13 pro|256gb"
    assert model_key_heuristic("MacBook Air M1 8gb", {}) == "macbook air m1"
    assert model_key_heuristic("PS5 con mando", {}) == "ps5"
    assert model_key_heuristic("bicicleta montaña", {}) is None


def test_storage_de_attrs_vale_para_qualquer_familia():
    assert model_key_heuristic("portatil apple", {"brand": "Apple", "model": "MacBook Air M1", "storage_capacity": "256 GB"}) == "apple macbook air m1|256gb"
    assert model_key_heuristic("portatil apple", {"brand": "Apple", "model": "MacBook Air M1", "storage_capacity": "512 GB"}) == "apple macbook air m1|512gb"
    assert model_key_heuristic("MacBook Air M1 8gb", {}) == "macbook air m1"


def test_comparables_mediana_e_percentil(sf):
    with sf() as s:
        search = make_search(s)
        for price in (200.0, 250.0, 300.0, 400.0):
            make_listing(s, search, price=price)
        make_listing(s, search, price=500.0, status="gone")
        make_listing(s, search, price=999.0, model_key="outro|1tb")
        s.commit()
        st = comparables(s, "apple iphone 13 pro|128gb", 200.0)
    assert st.n == 4
    assert st.median == 275.0
    assert st.percentile == 25
    assert st.pct_below == 27
    assert st.n_gone == 1


def test_comparables_amostra_pequena_sem_mediana(sf):
    with sf() as s:
        search = make_search(s)
        make_listing(s, search, price=100.0)
        s.commit()
        st = comparables(s, "apple iphone 13 pro|128gb", 90.0)
    assert st.median is None
    assert st.n == 1
    st_none = comparables(s, None, 90.0)
    assert st_none == Stats(None, 0, None, None, None, 0)


def test_comparables_agrega_entre_buscas(sf):
    """A amostra e do modelo, nao da busca: duas buscas sobrepostas somam."""
    with sf() as s:
        busca_a = make_search(s, name="busca A")
        busca_b = make_search(s, name="busca B")
        make_listing(s, busca_a, price=200.0)
        make_listing(s, busca_a, price=300.0)
        make_listing(s, busca_b, price=400.0)
        s.commit()
        st = comparables(s, "apple iphone 13 pro|128gb", 200.0)
    assert (st.n, st.median) == (3, 300.0)
