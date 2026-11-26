"""A versao LOCAL de uma busca: o mesmo produto, so perto de casa.

Buscando em maos o dono nao paga frete nem taxa de protecao, entao a local
aceita anuncio com ou sem envio. Modulo puro: so transforma URL e parametros.
"""
from __future__ import annotations

import json
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from app.wallapop.urlmap import RAIO_MAXIMO_KM

RAIO_PADRAO_KM = 25
# Perto de casa ha poucos anuncios: olhar de 30 em 30 minutos basta e gasta um
# sexto das paginas de uma busca de 5 minutos.
INTERVALO_PADRAO_MIN = 30

_TIRA_DA_URL = ("shipping", "is_shippable", "distance", "distance_in_km",
                "latitude", "longitude")


def raio_valido(texto: str) -> int | None:
    try:
        km = int(str(texto).strip())
    except ValueError:
        return None
    return km if 1 <= km <= RAIO_MAXIMO_KM else None


def params_locais(params: dict, raio_km: int, lat: str, lon: str) -> dict:
    """Os parametros da origem, sem exigir envio e presos ao raio."""
    locais = {k: v for k, v in params.items()
              if k not in ("shipping", "is_shippable", "distance")}
    locais.update(distance_in_km=str(raio_km), latitude=lat, longitude=lon)
    return locais


def raio_de(api_params: str) -> str:
    """O raio gravado na busca, ou vazio (parametros ilegiveis inclusive)."""
    try:
        return str(json.loads(api_params).get("distance_in_km") or "")
    except (ValueError, TypeError, AttributeError):
        return ""


def url_com_raio(url: str, raio_km: int) -> str:
    """A URL do site equivalente. Sem lat/lon, que o site tambem descarta."""
    partes = urlsplit(url)
    consulta = [(k, v) for k, v in parse_qsl(partes.query)
                if k not in _TIRA_DA_URL]
    consulta.append(("distance_in_km", str(raio_km)))
    return urlunsplit(partes._replace(query=urlencode(consulta)))
