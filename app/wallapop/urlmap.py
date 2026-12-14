"""Translate a wallapop.com search URL into internal API parameters."""

from __future__ import annotations

import logging
import math
from urllib.parse import parse_qsl, urlparse

from app.config import Config
from app.i18n import _

DEFAULT_LAT = "40.4168"
DEFAULT_LON = "-3.7038"

_DROP = {"filters_source"}
# The API answers 400 above this.
RAIO_MAXIMO_KM = 2000

logger = logging.getLogger(__name__)


def centro(cfg: Config | None = None) -> tuple[str, str]:
    """Regional search center, falling back to Madrid.

    Never empty: without latitude and longitude the API returns skewed results.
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
        raise ValueError(_("a URL precisa ser do wallapop.com"))
    path_clean = parsed.path.rstrip("/")
    if path_clean not in ("/search", "/app/search"):
        raise ValueError(_("a URL precisa ser de uma busca (caminho /search)"))
    params: dict[str, str] = {}
    for key, value in parse_qsl(parsed.query, keep_blank_values=False):
        if key not in _DROP:
            params[key] = value
    # The API only honors category_id (singular); category_ids is silently ignored.
    category_ids = params.pop("category_ids", None)
    if category_ids is not None:
        first, _sep, rest = category_ids.partition(",")
        if rest:
            logger.warning(
                "category_ids veio com lista (%s); usando so o primeiro (%s)",
                category_ids,
                first,
            )
        params.setdefault("category_id", first)
    # The site's `shipping=true` filters nothing in the API; `is_shippable=true` does.
    if params.pop("shipping", "").lower() == "true":
        params["is_shippable"] = "true"
    # `distance` (meters) is silently ignored; only `distance_in_km` filters.
    metros = params.pop("distance", None)
    if metros is not None and "distance_in_km" not in params:
        km = _km(metros)
        if km is not None:
            params["distance_in_km"] = str(km)
    if not params.get("keywords") and not params.get("category_id"):
        raise ValueError(_("a busca precisa ter palavras-chave ou categoria"))
    params.setdefault("source", "search_box")
    lat, lon = centro(cfg)
    # Coordinates pasted in the URL win over the bot's default center.
    params.setdefault("latitude", lat)
    params.setdefault("longitude", lon)
    return params


def params_for_sweep(params: dict[str, str], incremental: bool) -> dict[str, str]:
    """Full and baseline sweeps drop time_filter, or older listings would look sold."""
    result = dict(params)
    result["order_by"] = "newest"
    if incremental:
        # Overrides whatever the pasted URL had (e.g. lastWeek).
        result["time_filter"] = "today"
    else:
        result.pop("time_filter", None)
    return result
