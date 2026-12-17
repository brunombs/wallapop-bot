import pytest

from app.config import Config
from app.wallapop.urlmap import (
    interpretar,
    normalizar_entrada,
    params_for_sweep,
    search_url_to_params,
)

URL = (
    "https://es.wallapop.com/search?is_shippable=true&time_filter=lastWeek"
    "&min_sale_price=150&max_sale_price=300&keywords=iphone+13+pro&order_by=newest"
)


def test_url_do_site_vira_parametros_da_api():
    p = search_url_to_params(URL)
    assert p["keywords"] == "iphone 13 pro"
    # price filters never reach the sweep
    assert "min_sale_price" not in p and "max_sale_price" not in p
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
    # the request always carries lat/long, even if the field is cleared
    p = search_url_to_params(
        "https://es.wallapop.com/search?keywords=iphone", cfg=Config(center_lat="", center_lon="  ")
    )
    assert p["latitude"] == "40.4168"
    assert p["longitude"] == "-3.7038"


@pytest.mark.parametrize(
    "url",
    [
        "https://es.wallapop.com/item/iphone-123",
        "https://google.com/search?keywords=x",
        "https://es.wallapop.com/search?order_by=newest",
        "https://notwallapop.com/search?keywords=x",
        "https://es.wallapop.com/anything/search?keywords=x",
    ],
    ids=[
        "pagina-de-anuncio",
        "outro-site",
        "sem-termo-nem-categoria",
        "dominio-parecido",
        "outro-caminho",
    ],
)
def test_url_que_nao_e_busca_do_wallapop_e_rejeitada(url):
    with pytest.raises(ValueError):
        search_url_to_params(url)


def test_descarta_filters_source_e_aceita_so_categoria():
    p = search_url_to_params(
        "https://es.wallapop.com/search?keywords=x&filters_source=quick_filters"
    )
    assert "filters_source" not in p


def test_traduz_category_ids_plural_para_category_id_singular():
    # The API only accepts category_id; the plural is silently ignored.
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


def test_varredura_ordena_por_novos_e_so_a_incremental_filtra_hoje():
    p = search_url_to_params(URL)
    inc = params_for_sweep(p, incremental=True)
    assert inc["order_by"] == "newest"
    # the incremental sweep overrides the pasted URL
    assert inc["time_filter"] == "today"
    full = params_for_sweep(p, incremental=False)
    assert "time_filter" not in full
    assert full["order_by"] == "newest"
    assert p["time_filter"] == "lastWeek"  # original untouched


def test_params_for_sweep_incremental_forca_today_sem_time_filter_na_url():
    p = search_url_to_params("https://es.wallapop.com/search?keywords=iphone")
    assert "time_filter" not in p
    inc = params_for_sweep(p, incremental=True)
    assert inc["time_filter"] == "today"


def test_shipping_da_url_vira_is_shippable():
    """The site's `shipping=true` filters nothing in the API; `is_shippable` does."""
    p = search_url_to_params("https://es.wallapop.com/search?keywords=ps5+slim&shipping=true")
    assert "shipping" not in p
    assert p["is_shippable"] == "true"


def test_url_sem_envio_nao_ganha_filtro():
    p = search_url_to_params("https://es.wallapop.com/search?keywords=bmw+serie+1")
    assert "is_shippable" not in p and "shipping" not in p


def test_exige_envio_e_lido_dos_parametros(sf):
    """The pasted URL is the only source for `exige_envio`."""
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
    # the API silently ignores `distance`; only `distance_in_km` filters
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


# ---------------------------------------------------------------- typed input

ALVO = "https://es.wallapop.com/search?keywords=iphone"


@pytest.mark.parametrize(
    "entrada",
    [
        "es.wallapop.com/search?keywords=iphone",
        "  https://es.wallapop.com/search?keywords=iphone  \n",
        "\n\thttp://es.wallapop.com/search?keywords=iphone\n",
        "https://es.wallapop.com/search/?keywords=iphone",
        "https://ES.Wallapop.com./search?keywords=iphone",
        "https://es.wallapop.com:443/search?keywords=iphone",
        "https://es.wallapop.com/search?keywords=iphone#resultados",
    ],
)
def test_aceita_url_sem_esquema_com_espacos_e_fragmento(entrada):
    url = normalizar_entrada(entrada)
    assert url.startswith("https://es.wallapop.com/search")
    assert url.endswith("?keywords=iphone")
    assert "#" not in url


@pytest.mark.parametrize(
    "entrada", ["https://wallapop.com/search?keywords=x", "wallapop.com/app/search?keywords=x"]
)
def test_dominio_sem_subdominio_e_www_passam(entrada):
    assert "wallapop.com" in normalizar_entrada(entrada)


def test_texto_solto_vira_busca_por_palavras():
    assert normalizar_entrada("  iphone   13 pro \n") == (
        "https://es.wallapop.com/search?keywords=iphone+13+pro"
    )
    assert search_url_to_params("iphone 13 pro")["keywords"] == "iphone 13 pro"


def test_texto_com_simbolos_e_codificado():
    p = search_url_to_params("ps5 & jogos=2 #1")
    assert p["keywords"] == "ps5 & jogos=2 #1"


def test_texto_longo_demais_e_recusado():
    with pytest.raises(ValueError, match="longo demais"):
        normalizar_entrada("a " * 300)


@pytest.mark.parametrize("entrada", ["", "   ", "\n\n"])
def test_entrada_vazia_e_recusada(entrada):
    with pytest.raises(ValueError, match="Escreva o que você procura"):
        normalizar_entrada(entrada)


@pytest.mark.parametrize(
    "entrada",
    [
        "http://exemplo.com/x",
        "www.google.com",
        "qualquercoisa.com/busca?q=x",
        "ftp://es.wallapop.com/search?keywords=x",
        "https://wallapop.com.evil.com/search?keywords=x",
        "https://evilwallapop.com/search?keywords=x",
        "https://notwallapop.com/search?keywords=x",
        "wallapop.com@evil.com/search?keywords=x",
        "https://es.wallapop.com@evil.com/search?keywords=x",
        "https://user:senha@es.wallapop.com/search?keywords=x",
        "https://es.wallapop.com\\@evil.com/search?keywords=x",
        "https://xn--wallapop-9ya.com/search?keywords=x",
        "https://wаllapop.com/search?keywords=x",
        "https://es.wallapop.com:8080/search?keywords=x",
        "https://es.wallapop.com:abc/search?keywords=x",
        "https://es.wallapop.com /search?keywords=x",
        "https://[::1/search",
        "https://api.wallapop.com/search?keywords=x",
        "https://%77allapop.com/search?keywords=x",
    ],
)
def test_endereco_que_nao_e_do_wallapop_e_recusado(entrada):
    with pytest.raises(ValueError, match="não é do Wallapop"):
        normalizar_entrada(entrada)


@pytest.mark.parametrize("pais", ["it", "pt", "fr", "uk", "nl"])
def test_outros_paises_ficam_para_depois(pais):
    with pytest.raises(ValueError, match="só a Espanha"):
        normalizar_entrada(f"https://{pais}.wallapop.com/search?keywords=x")


@pytest.mark.parametrize(
    "url, trecho",
    [
        ("https://es.wallapop.com/item/iphone-13-123", "de um anúncio"),
        ("https://es.wallapop.com/app/item/iphone-13-123", "de um anúncio"),
        ("https://es.wallapop.com/user/maria-123", "de um perfil de vendedor"),
        ("https://es.wallapop.com/app/user/maria-123", "de um perfil de vendedor"),
        ("https://es.wallapop.com/", "não é de uma busca"),
        ("https://es.wallapop.com/coches-segunda-mano/", "não é de uma busca"),
    ],
)
def test_pagina_que_nao_e_busca_diz_o_que_fazer(url, trecho):
    with pytest.raises(ValueError, match=trecho) as exc:
        normalizar_entrada(url)
    assert "copie o endereço da barra" in str(exc.value)


def test_filtro_de_preco_sai_da_coleta_e_o_maximo_vira_teto_sugerido():
    lida = interpretar(URL)
    assert "min_sale_price" not in lida.params
    assert "max_sale_price" not in lida.params
    assert lida.teto_sugerido == 300
    assert lida.tinha_preco is True
    # the stored URL keeps what the site showed
    assert "max_sale_price=300" in lida.url


def test_so_preco_minimo_nao_sugere_teto():
    lida = interpretar(ALVO + "&min_sale_price=100")
    assert lida.teto_sugerido is None and lida.tinha_preco is True
    assert "min_sale_price" not in lida.params


@pytest.mark.parametrize("valor", ["abc", "0", "-5", "inf", "nan", ""])
def test_preco_maximo_ilegivel_nao_vira_teto(valor):
    lida = interpretar(ALVO + f"&max_sale_price={valor}")
    assert lida.teto_sugerido is None
    assert "max_sale_price" not in lida.params


def test_preco_maximo_com_virgula_e_decimal():
    assert interpretar(ALVO + "&max_sale_price=299.9").teto_sugerido == 299
    assert interpretar(ALVO + "&max_sale_price=299,9").teto_sugerido == 299


def test_sem_filtro_de_preco_nada_a_avisar():
    lida = interpretar(ALVO)
    assert lida.teto_sugerido is None and lida.tinha_preco is False


@pytest.mark.parametrize(
    "consulta",
    [
        "latitude=abc&longitude=-3.7",
        "latitude=91&longitude=-3.7",
        "latitude=40.4&longitude=181",
        "latitude=nan&longitude=2",
        "latitude=inf&longitude=2",
        "latitude=40.4",
        "longitude=2.1",
        "latitude=&longitude=",
    ],
)
def test_coordenadas_invalidas_caem_no_centro_da_instancia(consulta, cfg):
    from dataclasses import replace

    p = search_url_to_params(
        ALVO + "&" + consulta, cfg=replace(cfg, center_lat="41.3874", center_lon="2.1686")
    )
    assert (p["latitude"], p["longitude"]) == ("41.3874", "2.1686")


def test_coordenadas_validas_da_url_valem():
    p = search_url_to_params(ALVO + "&latitude=-33.9&longitude=151.2")
    assert (p["latitude"], p["longitude"]) == ("-33.9", "151.2")


def test_order_by_e_time_filter_da_url_nao_chegam_a_coleta():
    p = search_url_to_params(ALVO + "&order_by=price_low_to_high&time_filter=lastMonth")
    for incremental, esperado in ((True, "today"), (False, None)):
        coleta = params_for_sweep(p, incremental=incremental)
        assert coleta["order_by"] == "newest"
        assert coleta.get("time_filter") == esperado


def test_chave_repetida_vale_a_ultima():
    p = search_url_to_params("https://es.wallapop.com/search?keywords=iphone&keywords=ipad")
    assert p["keywords"] == "ipad"
    p = search_url_to_params(ALVO + "&category_ids=1&category_ids=2")
    assert p["category_id"] == "2"


def test_fragmento_nao_entra_nos_parametros():
    p = search_url_to_params("https://es.wallapop.com/search?keywords=iphone#keywords=ipad")
    assert p["keywords"] == "iphone"


def test_parametro_desconhecido_segue_para_a_api_sem_mudar():
    p = search_url_to_params(ALVO + "&condition=as_good_as_new&xyz=1")
    assert p["condition"] == "as_good_as_new" and p["xyz"] == "1"


def test_palavras_ganham_espacos_normalizados():
    p = search_url_to_params("https://es.wallapop.com/search?keywords=%20iphone%20%20%2013%20")
    assert p["keywords"] == "iphone 13"


@pytest.mark.parametrize(
    "entrada", ["3.0tdi", "usb3.0", "iphone 13.0", "macbook.air", '2.5"', "evil.com", "v1.2.3"]
)
def test_palavra_com_ponto_e_busca_por_texto(entrada):
    url = normalizar_entrada(entrada)
    assert url.startswith("https://es.wallapop.com/search?keywords=")
    assert "keywords=" + entrada.replace(" ", "+").replace('"', "%22") in url


def test_endereco_sem_esquema_do_wallapop_continua_valendo():
    assert normalizar_entrada("es.wallapop.com/search?keywords=x") == (
        "https://es.wallapop.com/search?keywords=x"
    )


@pytest.mark.parametrize(
    "entrada",
    ["www.evil.com", "evil.com/search", "wallapop.com.evil.com/search", "wallapop.com.evil.com"],
)
def test_endereco_estrangeiro_sem_esquema_continua_recusado(entrada):
    with pytest.raises(ValueError, match="não é do Wallapop"):
        normalizar_entrada(entrada)
