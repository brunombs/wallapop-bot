"""Local variant of a search: same product, within a radius of home.

Picked up in person there is no shipping fee, so shipping is not required.
"""

from __future__ import annotations

import json
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from app.wallapop.urlmap import RAIO_MAXIMO_KM

RAIO_PADRAO_KM = 25
# Few listings nearby, so a slower interval is enough.
INTERVALO_PADRAO_MIN = 30

_TIRA_DA_URL = ("shipping", "is_shippable", "distance", "distance_in_km", "latitude", "longitude")


def nome_sugerido(nome: str, cidade: str) -> str:
    return f"{nome.strip()} · {cidade or 'local'}"


def raio_valido(texto: str) -> int | None:
    try:
        km = int(str(texto).strip())
    except ValueError:
        return None
    return km if 1 <= km <= RAIO_MAXIMO_KM else None


def params_locais(params: dict, raio_km: int, lat: str, lon: str) -> dict:
    """Parent params without the shipping filter, bound to the radius."""
    locais = {k: v for k, v in params.items() if k not in ("shipping", "is_shippable", "distance")}
    locais.update(distance_in_km=str(raio_km), latitude=lat, longitude=lon)
    return locais


def raio_de(api_params: str) -> str:
    """Stored radius, or "" when missing or unreadable."""
    try:
        return str(json.loads(api_params).get("distance_in_km") or "")
    except (ValueError, TypeError, AttributeError):
        return ""


def url_com_raio(url: str, raio_km: int) -> str:
    """Equivalent site URL. lat/lon are dropped, as the site does."""
    partes = urlsplit(url)
    consulta = [(k, v) for k, v in parse_qsl(partes.query) if k not in _TIRA_DA_URL]
    consulta.append(("distance_in_km", str(raio_km)))
    return urlunsplit(partes._replace(query=urlencode(consulta)))
