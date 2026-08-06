"""Converte a URL de busca do site em parametros da API interna.

A varredura completa e a baseline removem time_filter: se ficasse, a busca
so veria a ultima semana e marcaria como vendido tudo que e mais antigo.
"""
from __future__ import annotations

import logging
from urllib.parse import parse_qsl, urlparse

DEFAULT_LAT = "40.4168"
DEFAULT_LON = "-3.7038"

_DROP = {"filters_source"}

logger = logging.getLogger(__name__)


def search_url_to_params(url: str) -> dict[str, str]:
    parsed = urlparse(url.strip())
    host = (parsed.hostname or "").lower()
    if host != "wallapop.com" and not host.endswith(".wallapop.com"):
        raise ValueError("a URL precisa ser do wallapop.com")
    path_clean = parsed.path.rstrip("/")
    if path_clean not in ("/search", "/app/search"):
        raise ValueError("a URL precisa ser de uma busca (caminho /search)")
    params: dict[str, str] = {}
    for key, value in parse_qsl(parsed.query, keep_blank_values=False):
        if key not in _DROP:
            params[key] = value
    # A API real so aceita category_id (singular); category_ids (plural) e
    # ignorado em silencio, entao nunca pode ser enviado adiante.
    category_ids = params.pop("category_ids", None)
    if category_ids is not None:
        first, _, rest = category_ids.partition(",")
        if rest:
            logger.warning(
                "category_ids veio com lista (%s); usando so o primeiro (%s)",
                category_ids, first,
            )
        params.setdefault("category_id", first)
    if not params.get("keywords") and not params.get("category_id"):
        raise ValueError("a busca precisa ter palavras-chave ou categoria")
    params.setdefault("source", "search_box")
    params.setdefault("latitude", DEFAULT_LAT)
    params.setdefault("longitude", DEFAULT_LON)
    return params


def params_for_sweep(params: dict[str, str], incremental: bool) -> dict[str, str]:
    result = dict(params)
    result["order_by"] = "newest"
    if incremental:
        # incremental sempre forca "today", mesmo sobrescrevendo o que veio
        # da URL colada (ex.: lastWeek); efeito colateral: com time_filter
        # valido a pagina retorna cheia.
        result["time_filter"] = "today"
    else:
        result.pop("time_filter", None)
    return result
