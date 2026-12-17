"""Translate a wallapop.com search URL into internal API parameters."""

from __future__ import annotations

import logging
import math
import re
from dataclasses import dataclass
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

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


# What the user pasted looks like an address: a scheme, "www." or "host.tld/...".
_PARECE_ENDERECO = re.compile(r"^[\w-]+(?:\.[\w-]+)+\.?(?:[/:?#@]|$)")
_HOST_VALIDO = re.compile(r"^[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)*$")
_PAIS = re.compile(r"^[a-z]{2}$")
_DOMINIO = "wallapop.com"
_PREFIXOS_ACEITOS = {"es", "www"}
_TEXTO_MAXIMO = 200


@dataclass(frozen=True)
class UrlInterpretada:
    """A search URL ready to store, plus what was set aside from it."""

    url: str
    params: dict[str, str]
    teto_sugerido: int | None = None
    tinha_preco: bool = False


def _parece_endereco(texto: str) -> bool:
    if "://" in texto:
        return True
    if any(c.isspace() for c in texto):
        return False
    return texto.lower().startswith("www.") or bool(_PARECE_ENDERECO.match(texto))


def normalizar_entrada(texto: str) -> str:
    """The canonical https URL for what was typed: a Wallapop search URL or free text.

    Free text becomes a keywords search; anything that looks like an address but is
    not a Spanish Wallapop search raises ValueError with a message for the user.
    """
    bruto = (texto or "").strip()
    if not bruto:
        raise ValueError(_("Escreva o que você procura ou cole o endereço de uma busca."))
    if not _parece_endereco(bruto):
        palavras = " ".join(bruto.split())
        if len(palavras) > _TEXTO_MAXIMO:
            raise ValueError(
                _("O texto da busca é longo demais (até %(max)s letras).", max=_TEXTO_MAXIMO)
            )
        return f"https://es.{_DOMINIO}/search?{urlencode({'keywords': palavras})}"
    return _url_do_wallapop(bruto)


def _fora_do_wallapop() -> ValueError:
    return ValueError(
        _(
            "Esse endereço não é do Wallapop. Cole o endereço de uma busca do "
            "es.wallapop.com ou escreva só o que procura."
        )
    )


def _url_do_wallapop(bruto: str) -> str:
    comeca_com_esquema = "://" in bruto
    try:
        partes = urlsplit(bruto if comeca_com_esquema else f"https://{bruto}")
        porta = partes.port
        host = (partes.hostname or "").lower().rstrip(".")
    except ValueError:
        raise _fora_do_wallapop() from None
    # Credentials, odd ports, IDN or punycode hosts never belong to a real search.
    if partes.scheme.lower() not in ("http", "https") or partes.username or partes.password:
        raise _fora_do_wallapop()
    if "@" in partes.netloc or porta not in (None, 80, 443):
        raise _fora_do_wallapop()
    if not host.isascii() or not _HOST_VALIDO.match(host) or "xn--" in host:
        raise _fora_do_wallapop()
    if host != _DOMINIO and not host.endswith("." + _DOMINIO):
        raise _fora_do_wallapop()
    prefixo = host[: -len(_DOMINIO) - 1] if host != _DOMINIO else ""
    if prefixo and prefixo not in _PREFIXOS_ACEITOS:
        if _PAIS.match(prefixo):
            raise ValueError(_("Por enquanto só a Espanha (es.wallapop.com)."))
        raise _fora_do_wallapop()
    caminho = partes.path.rstrip("/")
    if caminho not in ("/search", "/app/search"):
        raise ValueError(_erro_de_caminho(caminho))
    # The fragment never reaches the API.
    return urlunsplit(("https", host, partes.path, partes.query, ""))


def _erro_de_caminho(caminho: str) -> str:
    if caminho.startswith(("/item", "/app/item")):
        return _(
            "Esse endereço é de um anúncio, não de uma busca. "
            "Abra a busca no site e copie o endereço da barra do navegador."
        )
    if caminho.startswith(("/user", "/app/user", "/profile", "/app/profile")):
        return _(
            "Esse endereço é de um perfil de vendedor, não de uma busca. "
            "Abra a busca no site e copie o endereço da barra do navegador."
        )
    return _(
        "Esse endereço não é de uma busca. "
        "Abra a busca no site e copie o endereço da barra do navegador."
    )


def _coordenada(valor: str | None, limite: float) -> bool:
    try:
        numero = float(valor or "")
    except ValueError:
        return False
    return math.isfinite(numero) and abs(numero) <= limite


def _preco(valor: str | None) -> int | None:
    try:
        numero = float((valor or "").replace(",", "."))
    except ValueError:
        return None
    return int(numero) if math.isfinite(numero) and numero > 0 else None


def interpretar(entrada: str, cfg: Config | None = None) -> UrlInterpretada:
    """Parse a typed search (free text or URL) into the URL and the API params."""
    url = normalizar_entrada(entrada)
    partes = urlsplit(url)
    params: dict[str, str] = {}
    # Repeated keys: the last one wins.
    for key, value in parse_qsl(partes.query, keep_blank_values=False):
        if key not in _DROP:
            params[key] = " ".join(value.split()) if key == "keywords" else value
    # Price filters would hide the dearer listings from the comparison price, so
    # they never reach the sweep; the maximum becomes a suggested cap instead.
    minimo = params.pop("min_sale_price", None)
    maximo = params.pop("max_sale_price", None)
    teto = _preco(maximo)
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
    # Coordinates in the URL win over the instance center, but only as a valid pair.
    if not (_coordenada(params.get("latitude"), 90) and _coordenada(params.get("longitude"), 180)):
        params.pop("latitude", None)
        params.pop("longitude", None)
    lat, lon = centro(cfg)
    params.setdefault("latitude", lat)
    params.setdefault("longitude", lon)
    return UrlInterpretada(
        url=url,
        params=params,
        teto_sugerido=teto,
        tinha_preco=minimo is not None or maximo is not None,
    )


def search_url_to_params(url: str, cfg: Config | None = None) -> dict[str, str]:
    return interpretar(url, cfg).params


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
