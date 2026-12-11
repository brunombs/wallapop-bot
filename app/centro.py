"""Where distances are measured from: the search's city, else the instance's."""

from __future__ import annotations

import os
from dataclasses import dataclass

from app.config import Config
from app.config_dinamica import config_efetiva, valores_no_banco
from app.municipios import nome_curto
from app.wallapop.urlmap import DEFAULT_LAT, DEFAULT_LON, centro


@dataclass(frozen=True)
class Centro:
    # Empty when only coordinates were configured.
    nome: str
    lat: float
    lon: float
    # False for the built-in Madrid default, which nobody chose.
    definido: bool = True

    @property
    def ponto(self) -> tuple[float, float]:
        return self.lat, self.lon


def centro_da_instancia(session, cfg: Config | None = None) -> Centro:
    efetiva = config_efetiva(session, cfg)
    lat, lon = centro(efetiva)
    guardados = valores_no_banco(session)
    definido = bool({"centro_nome", "center_lat"} & guardados.keys()) or bool(
        os.environ.get("CENTER_LAT")
    )
    try:
        ponto = float(lat), float(lon)
    except ValueError:
        ponto, definido = (float(DEFAULT_LAT), float(DEFAULT_LON)), False
    nome = nome_curto(efetiva.centro_nome)
    if not nome and ponto == (float(DEFAULT_LAT), float(DEFAULT_LON)):
        nome = "Madrid"
    return Centro(nome, *ponto, definido=definido)


def centro_da_propria_busca(search) -> Centro | None:
    """The city set on the search itself, if any."""
    lat, lon = getattr(search, "centro_lat", None), getattr(search, "centro_lon", None)
    if lat is None or lon is None:
        return None
    return Centro(nome_curto(search.centro_nome), lat, lon)


def centro_efetivo(session, search, cfg: Config | None = None) -> Centro:
    return centro_da_propria_busca(search) or centro_da_instancia(session, cfg)


def coordenadas_da_api(session, search, cfg: Config | None = None) -> tuple[str, str]:
    """Latitude and longitude for the Wallapop params of a local search."""
    proprio = centro_da_propria_busca(search)
    if proprio is not None:
        return str(proprio.lat), str(proprio.lon)
    return centro(config_efetiva(session, cfg))
