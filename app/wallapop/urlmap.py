"""Converte a URL de busca do site em parametros da API interna.

A varredura completa e a baseline removem time_filter: se ficasse, a busca
so veria a ultima semana e marcaria como vendido tudo que e mais antigo.
"""

from __future__ import annotations

import logging
import math
from urllib.parse import parse_qsl, urlparse

from app.config import Config

DEFAULT_LAT = "40.4168"
DEFAULT_LON = "-3.7038"

_DROP = {"filters_source"}
# acima disto a API responde 400
RAIO_MAXIMO_KM = 2000

logger = logging.getLogger(__name__)


def centro(cfg: Config | None = None) -> tuple[str, str]:
    """Centro regional da busca, com Madri como ultimo recurso.

    O `cfg` que chega aqui vem de `config_efetiva`, entao o centro salvo no
    painel vence o do `.env`. Campo apagado cai para Madri, e nunca para vazio:
    sem latitude e longitude o Wallapop devolve resultado torto, entao toda
    requisicao precisa sair com as duas.
    """
    lat = (getattr(cfg, "center_lat", "") or "").strip() or DEFAULT_LAT
    lon = (getattr(cfg, "center_lon", "") or "").strip() or DEFAULT_LON
    return lat, lon


def _km(metros: str) -> int | None:
    try:
        valor = float(metros)
    except ValueError:
        return None
    if not math.isfinite(valor) or valor <= 0:
        return None
    return min(RAIO_MAXIMO_KM, max(1, math.ceil(valor / 1000)))


def search_url_to_params(url: str, cfg: Config | None = None) -> dict[str, str]:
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
                category_ids,
                first,
            )
        params.setdefault("category_id", first)
    # O `shipping=true` que o site poe na URL NAO filtra nada na API: medido
    # ao vivo em 22/11/2026, 32 itens e 23 com envio, igual a sem filtro. O
    # filtro de verdade e `is_shippable=true` (23 de 23). E e ele que diz se a
    # busca exige envio (`Search.exige_envio`).
    if params.pop("shipping", "").lower() == "true":
        params["is_shippable"] = "true"
    # `distance` (em metros) e ignorado em silencio pela API: so o
    # `distance_in_km` filtra o raio. Quem vier em km vence.
    metros = params.pop("distance", None)
    if metros is not None and "distance_in_km" not in params:
        km = _km(metros)
        if km is not None:
            params["distance_in_km"] = str(km)
    if not params.get("keywords") and not params.get("category_id"):
        raise ValueError("a busca precisa ter palavras-chave ou categoria")
    params.setdefault("source", "search_box")
    lat, lon = centro(cfg)
    # a lat/long colada na URL manda: quem escolheu outro ponto na tela do
    # Wallapop quis aquele ponto, nao o centro geral do bot
    params.setdefault("latitude", lat)
    params.setdefault("longitude", lon)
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
