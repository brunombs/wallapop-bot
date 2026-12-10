"""The gate against real Apple Watch listing phrases.

Battery wear, a missing charger, scratches and a missing strap do not block.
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
    # ceiling 150, margin 15%, Series 10 only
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
def test_relogio_com_defeito_e_calado(titulo, descricao, motivo):
    assert explica_alvo(*_cenario(descricao, titulo)) == (False, motivo)


@pytest.mark.parametrize(
    "descricao",
    [
        "Salud de batería al 85%. Dura todo el día sin problemas.",
        "Se vende únicamente el reloj, sin correa ni cargador.",
        # even a deep scratch passes
        "Lo único que tiene de pega es que cuenta con un arañazo algo profundo "
        "(ver foto 3) pero que te tienes que fijar bastante para verlo.",
        "Presenta ciertas marcas en la pantalla típicas de uso. Ninguna ralla "
        "profunda, todas son superficiales.",
        "⚠️ ESTÁ UN POCO RAYADO, COMO SE PUEDE APRECIAR EN LAS FOTOGRAFÍAS.",
        # account and accessory phrases from clean listings
        "Restablecido de fábrica y desvinculado de mi cuenta de icloud.",
        "2 correas: la correa original de apple + una correa de imitación de regalo.",
        "Como nuevo, solo caja abierta, cero marcas de uso.",
    ],
)
def test_relogio_em_bom_estado_passa(descricao):
    assert explica_alvo(*_cenario(descricao)) == (True, MOTIVO_ABAIXO_DO_TETO)
