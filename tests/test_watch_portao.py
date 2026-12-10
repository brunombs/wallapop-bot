"""O portao diante de anuncios REAIS de Apple Watch (acervo de producao, 12/2026).

As travas do Watch sao as gerais (tela, bloqueio, lixo). Estes casos fixam o
que elas fazem com o jeito de escrever de quem vende relogio, e o que o dono
decidiu deixar passar (06/12/2026): bateria e falta de carregador nao calam,
arranhao nao cala, relogio sem correa nao cala.
"""

import pytest

from app.ai.portao import (
    MOTIVO_ABAIXO_DO_TETO,
    MOTIVO_BLOQUEIO,
    MOTIVO_LIXO,
    MOTIVO_TELA,
    explica_alvo,
)
from app.models import Analysis, Listing, Search


def _cenario(descricao, titulo="Apple Watch Series 10 42mm"):
    # A busca 12 de producao: teto 150, margem 15%, so Series 10.
    search = Search(
        name="Apple Watch Series 10",
        url="u",
        api_params="{}",
        min_score=70,
        teto_eur=150,
        margem_pct=15,
        variantes_permitidas="watch_series_10*",
        profile_key="watch",
    )
    listing = Listing(id="w1", title=titulo, description=descricao, price=140)
    analysis = Analysis(
        listing_id="w1",
        trigger="new",
        score=80,
        profile_key="watch",
        variant_key="watch_series_10_42_aluminio_gps",
        fallback_key="watch_series_10",
    )
    return search, listing, analysis


@pytest.mark.parametrize(
    "titulo,descricao,motivo",
    [
        (
            "Apple watch rosa series 10",
            "Apple Watch 42mm series 10 con caja en tono rosa.\n- pantalla rota pero funciona",
            MOTIVO_TELA,
        ),
        (
            "Apple Watch Series 10 GPS + Cellular 46 mm 64gb",
            "Tiene la pantalla rota de un lado pero funciona perfectamente .",
            MOTIVO_TELA,
        ),
        (
            "Apple Watch Series 10 46 mm AVERIADO",
            "Le pongo a cargar y no carga. Correa en perfecto estado.",
            MOTIVO_LIXO,
        ),
        (
            "Apple Watch Series 10 42mm Oro rosa",
            "- icloud bloqueado o libre no verificado: se vende para piezas tal cual",
            MOTIVO_BLOQUEIO,
        ),
    ],
)
def test_cala(titulo, descricao, motivo):
    assert explica_alvo(*_cenario(descricao, titulo)) == (False, motivo)


@pytest.mark.parametrize(
    "descricao",
    [
        # Bateria e carregador: decisao do dono, saem no aviso e nao calam.
        "Salud de batería al 85%. Dura todo el día sin problemas.",
        "Se vende únicamente el reloj, sin correa ni cargador.",
        # Arranhao, mesmo "algo profundo", passa: e o que o dono quer ver.
        "Lo único que tiene de pega es que cuenta con un arañazo algo profundo "
        "(ver foto 3) pero que te tienes que fijar bastante para verlo.",
        "Presenta ciertas marcas en la pantalla típicas de uso. Ninguna ralla "
        "profunda, todas son superficiales.",
        "⚠️ ESTÁ UN POCO RAYADO, COMO SE PUEDE APRECIAR EN LAS FOTOGRAFÍAS.",
        # Conta e acessorio: frases de quem vende limpo.
        "Restablecido de fábrica y desvinculado de mi cuenta de icloud.",
        "2 correas: la correa original de apple + una correa de imitación de regalo.",
        "Como nuevo, solo caja abierta, cero marcas de uso.",
    ],
)
def test_passa(descricao):
    assert explica_alvo(*_cenario(descricao)) == (True, MOTIVO_ABAIXO_DO_TETO)
