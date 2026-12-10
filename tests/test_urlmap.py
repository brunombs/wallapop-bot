import pytest

from app.config import Config
from app.wallapop.urlmap import params_for_sweep, search_url_to_params

URL = (
    "https://es.wallapop.com/search?is_shippable=true&time_filter=lastWeek"
    "&min_sale_price=150&max_sale_price=300&keywords=iphone+13+pro&order_by=newest"
)


def test_converte_url_do_site():
    p = search_url_to_params(URL)
    assert p["keywords"] == "iphone 13 pro"
    assert p["min_sale_price"] == "150"
    assert p["max_sale_price"] == "300"
    assert p["is_shippable"] == "true"
    assert p["source"] == "search_box"
    assert p["latitude"] == "40.4168"
    assert p["longitude"] == "-3.7038"


def test_preserva_lat_long_da_url():
    p = search_url_to_params(URL + "&latitude=41.38&longitude=2.17")
    assert p["latitude"] == "41.38"
    assert p["longitude"] == "2.17"


def test_centro_vem_da_config(cfg):
    from dataclasses import replace

    p = search_url_to_params(
        "https://es.wallapop.com/search?keywords=iphone",
        cfg=replace(cfg, center_lat="41.3874", center_lon="2.1686"),
    )
    assert p["latitude"] == "41.3874"
    assert p["longitude"] == "2.1686"


def test_centro_em_branco_cai_para_madri():
    # o request tem que sair sempre com lat/long, mesmo com o campo apagado
    p = search_url_to_params(
        "https://es.wallapop.com/search?keywords=iphone", cfg=Config(center_lat="", center_lon="  ")
    )
    assert p["latitude"] == "40.4168"
    assert p["longitude"] == "-3.7038"


def test_rejeita_url_que_nao_e_busca():
    with pytest.raises(ValueError):
        search_url_to_params("https://es.wallapop.com/item/iphone-123")
    with pytest.raises(ValueError):
        search_url_to_params("https://google.com/search?keywords=x")
    with pytest.raises(ValueError):
        search_url_to_params("https://es.wallapop.com/search?order_by=newest")
    with pytest.raises(ValueError):
        search_url_to_params("https://notwallapop.com/search?keywords=x")
    with pytest.raises(ValueError):
        search_url_to_params("https://es.wallapop.com/anything/search?keywords=x")


def test_descarta_filters_source_e_aceita_so_categoria():
    p = search_url_to_params(
        "https://es.wallapop.com/search?keywords=x&filters_source=quick_filters"
    )
    assert "filters_source" not in p


def test_traduz_category_ids_plural_para_category_id_singular():
    # A API real so aceita category_id (singular); o plural e ignorado em
    # silencio, entao nunca pode ser enviado.
    p = search_url_to_params("https://es.wallapop.com/search?category_ids=24200")
    assert p["category_id"] == "24200"
    assert "category_ids" not in p


def test_category_ids_com_lista_usa_o_primeiro_e_avisa(caplog):
    with caplog.at_level("WARNING"):
        p = search_url_to_params("https://es.wallapop.com/search?category_ids=24200,100")
    assert p["category_id"] == "24200"
    assert "category_ids" not in p
    assert any("category_ids" in rec.message for rec in caplog.records)


def test_aceita_url_so_com_category_id_singular():
    p = search_url_to_params("https://es.wallapop.com/search?category_id=100")
    assert p["category_id"] == "100"


def test_params_for_sweep():
    p = search_url_to_params(URL)
    inc = params_for_sweep(p, incremental=True)
    assert inc["order_by"] == "newest"
    # incremental sobrescreve o que veio na URL colada (mesmo lastWeek)
    assert inc["time_filter"] == "today"
    full = params_for_sweep(p, incremental=False)
    assert "time_filter" not in full
    assert full["order_by"] == "newest"
    assert p["time_filter"] == "lastWeek"  # original intacto


def test_params_for_sweep_incremental_forca_today_sem_time_filter_na_url():
    p = search_url_to_params("https://es.wallapop.com/search?keywords=iphone")
    assert "time_filter" not in p
    inc = params_for_sweep(p, incremental=True)
    assert inc["time_filter"] == "today"


def test_shipping_da_url_vira_is_shippable():
    """O `shipping=true` do site nao filtra nada na API: ao vivo, em 22/11/2026,
    32 itens e 23 com envio, igual a sem filtro. `is_shippable=true` devolveu
    23 de 23. As buscas com `shipping` recebiam 25 a 45% de anuncio sem envio."""
    p = search_url_to_params("https://es.wallapop.com/search?keywords=ps5+slim&shipping=true")
    assert "shipping" not in p
    assert p["is_shippable"] == "true"


def test_url_sem_envio_nao_ganha_filtro():
    p = search_url_to_params("https://es.wallapop.com/search?keywords=bmw+serie+1")
    assert "is_shippable" not in p and "shipping" not in p


def test_exige_envio_e_lido_dos_parametros(sf):
    """Uma fonte so: a URL colada. O campo separado `exige_envio` podia
    discordar dela, e quem decidia era o campo."""
    import json

    from sqlalchemy import select

    from app.models import Search
    from tests.factories import make_search

    with sf() as s:
        com = make_search(
            s,
            api_params=json.dumps(
                search_url_to_params("https://es.wallapop.com/search?keywords=x&shipping=true")
            ),
        )
        sem = make_search(
            s,
            api_params=json.dumps(
                search_url_to_params("https://es.wallapop.com/search?keywords=x")
            ),
        )
        s.commit()
        assert com.exige_envio is True and sem.exige_envio is False
        dispensam = s.execute(select(Search.id).where(~Search.exige_envio)).scalars().all()
        assert dispensam == [sem.id]


BASE = "https://es.wallapop.com/search?keywords=iphone"


def test_distance_em_metros_vira_distance_in_km():
    # a API ignora `distance` em silencio; so `distance_in_km` filtra o raio
    p = search_url_to_params(BASE + "&distance=20500")
    assert p["distance_in_km"] == "21"
    assert "distance" not in p


def test_distance_in_km_vence_o_distance():
    p = search_url_to_params(BASE + "&distance=90000&distance_in_km=25")
    assert p["distance_in_km"] == "25"
    assert "distance" not in p


@pytest.mark.parametrize(
    "metros, esperado",
    [
        ("100", "1"),
        ("9000000", "2000"),
        ("abc", None),
        ("0", None),
        ("inf", None),
    ],
)
def test_distance_respeita_os_limites_da_api(metros, esperado):
    p = search_url_to_params(BASE + f"&distance={metros}")
    assert p.get("distance_in_km") == esperado
    assert "distance" not in p
