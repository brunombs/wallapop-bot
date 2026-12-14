"""Client for Wallapop's internal API. Every call to Wallapop goes through here."""

from __future__ import annotations

import re
import time
import uuid
from typing import Any

from app.config import Config

API_SEARCH = "https://api.wallapop.com/api/v3/search"
API_ITEM = "https://api.wallapop.com/api/v3/items/{item_id}"
# Seller profile and counters: no auth needed, same headers as search. They are
# the only source of `register_date` and completed sales. The old
# /api/v1/review.json/user/{id}/received endpoint returns 404.
API_USER = "https://api.wallapop.com/api/v3/users/{user_id}"
API_USER_STATS = "https://api.wallapop.com/api/v3/users/{user_id}/stats"
_RETRY_WAITS = (0, 5, 15)


def build_headers(device_id: str, mpid: str) -> dict[str, str]:
    # device_id/mpid are generated once per client and stay stable for its lifetime.
    return {
        "accept": "application/json, text/plain, */*",
        "accept-language": "es,es-ES;q=0.9",
        "deviceos": "0",
        "x-deviceos": "0",
        "x-appversion": "825350",
        "x-deviceid": device_id,
        "mpid": mpid,
        "trackinguserid": mpid,
        "referer": "https://es.wallapop.com/",
        "origin": "https://es.wallapop.com",
    }


# After the real results the API continues into "similar items"; following
# next_page there collects tens of thousands of unrelated accessories.
_SECAO_DOS_PARECIDOS = "similar_items_search_results"


class WallapopError(Exception):
    pass


class WallapopBlocked(WallapopError):
    pass


class WallapopSchemaError(WallapopError):
    pass


class WallapopNotFound(WallapopError):
    """404: the resource no longer exists. An answer, not a failure.

    Subclasses WallapopError so generic handlers keep skipping deleted items;
    callers that care (seller profile: "account gone") catch it first.
    """


def _shipping_tri(shipping: dict | None) -> bool | None:
    # Tri-state. The seller's choice (user_allows_shipping) wins over platform
    # capability (item_is_shippable); neither present means unknown, not False.
    if not isinstance(shipping, dict):
        return None
    if "user_allows_shipping" in shipping:
        return bool(shipping["user_allows_shipping"])
    if "item_is_shippable" in shipping:
        return bool(shipping["item_is_shippable"])
    return None


def atributos_de_veiculo(raw: dict[str, Any]) -> dict[str, Any]:
    """Year, km, doors and coordinates of a car or motorbike listing.

    Copied into `listings.attrs` because raw payloads are purged after a few
    days. Accepts both search (bare value) and detail (`{"value": ...}`)
    shapes. Items with neither year nor km are not vehicles and return {}.
    """
    tipo = raw.get("type_attributes") or {}

    def inteiro(chave: str) -> int | None:
        valor = tipo.get(chave)
        if isinstance(valor, dict):
            valor = valor.get("value")
        try:
            return int(float(valor))
        except (TypeError, ValueError, OverflowError):
            return None

    saida: dict[str, Any] = {}
    for destino, origem in (("ano", "year"), ("km", "km"), ("portas", "doors")):
        valor = inteiro(origem)
        if valor is not None:
            saida[destino] = valor
    if "ano" not in saida and "km" not in saida:
        return {}
    saida.update(coordenadas(raw))
    return saida


def coordenadas(raw: dict[str, Any]) -> dict[str, float]:
    """`{"lat", "lon"}` of the listing, or empty."""
    local = raw.get("location") or {}
    lat, lon = local.get("latitude"), local.get("longitude")
    if isinstance(lat, (int, float)) and isinstance(lon, (int, float)):
        return {"lat": lat, "lon": lon}
    return {}


def normalize_search_item(raw: dict[str, Any]) -> dict[str, Any]:
    if "id" not in raw or "title" not in raw or "price" not in raw:
        raise WallapopSchemaError("item de busca sem id, titulo ou preco")
    try:
        price = float(raw["price"]["amount"])
        currency = raw["price"].get("currency", "EUR")
    except (TypeError, KeyError, ValueError) as exc:
        raise WallapopSchemaError(f"preco em formato inesperado: {exc}") from exc
    images = raw.get("images") or []
    urls = (images[0].get("urls") if images else {}) or {}
    return {
        "id": str(raw["id"]),
        "title": raw.get("title") or "",
        "description": _extract_description(raw.get("description")),
        "price": price,
        "currency": currency,
        "reserved": bool((raw.get("reserved") or {}).get("flag")),
        "shipping": _shipping_tri(raw.get("shipping")),
        "refurbished": bool((raw.get("is_refurbished") or {}).get("flag")),
        "bumped": ((raw.get("bump") or {}).get("type") or "none") != "none",
        "posted_at_ms": raw.get("created_at"),
        "web_slug": raw.get("web_slug") or "",
        "user_id": raw.get("user_id"),
        "city": (raw.get("location") or {}).get("city"),
        "image_url": urls.get("medium") or urls.get("small"),
        "veiculo": atributos_de_veiculo(raw),
        "coordenadas": coordenadas(raw),
        # Keep the raw payload so future rules can use fields we drop today
        # without re-scraping.
        "raw": raw,
    }


def _extract_description(value: Any) -> str:
    # Detail wraps it as {"original": ...}; search sends a plain string.
    if isinstance(value, str):
        return value
    if isinstance(value, dict):
        return value.get("original") or value.get("translated") or ""
    return ""


def normalize_detail(raw: dict[str, Any]) -> dict[str, Any]:
    if "id" not in raw:
        raise WallapopSchemaError("detalhe sem id")
    type_attrs = raw.get("type_attributes") or {}

    def attr(key: str) -> str | None:
        value = type_attrs.get(key) or {}
        if isinstance(value, dict):
            return value.get("text") or value.get("value")
        return None

    def valor_de_maquina(key: str) -> str | None:
        value = type_attrs.get(key) or {}
        return value.get("value") if isinstance(value, dict) else None

    counters = raw.get("counters") or {}
    # Detail wraps the price in {"cash": {...}}. Missing is None, never 0 (not free).
    preco = ((raw.get("price") or {}).get("cash") or {}).get("amount")
    try:
        preco = float(preco) if preco is not None else None
    except (TypeError, ValueError):
        preco = None
    attrs = {}
    for key in ("brand", "model", "storage_capacity", "color", "condition"):
        if attr(key):
            attrs[key] = str(attr(key))
    # `condition` keeps the display text ("Como nuevo"); `condition_value` keeps
    # the machine value (`has_given_it_all`) that defect checks compare against.
    if valor_de_maquina("condition"):
        attrs["condition_value"] = str(valor_de_maquina("condition"))
    attrs.update(coordenadas(raw))
    attrs.update(atributos_de_veiculo(raw))
    try:
        views = int(counters.get("views") or 0)
        favorites = int(counters.get("favorites") or 0)
    except (ValueError, TypeError):
        raise WallapopSchemaError("contadores em formato inesperado") from None
    return {
        "id": str(raw["id"]),
        "description": _extract_description(raw.get("description")),
        "attrs": attrs,
        "shipping": _shipping_tri(raw.get("shipping")),
        "price": preco,
        "views": views,
        "favorites": favorites,
        "raw": raw,
    }


def _contador(counters: Any, tipo: str) -> int | None:
    """Read a counter from /stats, which is a list of {"type", "value"}, not a dict.

    Missing returns None, never 0: the suspicious-seller rule decides on zero.
    """
    if not isinstance(counters, list):
        return None
    for entrada in counters:
        if isinstance(entrada, dict) and entrada.get("type") == tipo:
            try:
                return int(entrada.get("value"))
            except (TypeError, ValueError):
                return None
    return None


def normalize_user_profile(raw: dict[str, Any]) -> dict[str, Any]:
    if "id" not in raw:
        raise WallapopSchemaError("perfil de vendedor sem id")
    registro = raw.get("register_date")
    if not isinstance(registro, (int, float)):
        registro = None
    return {
        "id": str(raw["id"]),
        # Epoch milliseconds; converted to datetime by the caller that stores it.
        "registrado_em_ms": registro,
        "tipo": raw.get("type"),
        "featured": bool(raw.get("featured")),
        "raw": raw,
    }


def normalize_user_stats(raw: dict[str, Any]) -> dict[str, Any]:
    counters = raw.get("counters")
    nota = raw.get("rating_average")
    try:
        nota = float(nota) if nota is not None else None
    except (TypeError, ValueError):
        nota = None
    return {
        # Completed sales, not `publish`: scammers publish a lot and sell nothing.
        "vendas": _contador(counters, "sells"),
        "avaliacoes": _contador(counters, "reviews"),
        "denuncias": _contador(counters, "reports_received"),
        "nota": nota,
        "raw": raw,
    }


# What a browser sends for an <img>; the API headers would look odd on the CDN.
_CABECALHOS_DE_IMAGEM = {
    "Accept": "image/avif,image/webp,image/apng,image/*,*/*;q=0.8",
    "Referer": "https://es.wallapop.com/",
}


class _ImagensDoCdn:
    """Image CDN access with the API's browser session and request queue."""

    def __init__(self, session, gate):
        self._session = session
        self._gate = gate

    def get(self, url: str):
        self._gate.wait()
        try:
            resp = self._session.get(
                url, headers=_CABECALHOS_DE_IMAGEM, timeout=8, allow_redirects=False
            )
        except Exception as exc:
            raise OSError(str(exc)) from exc
        if resp.status_code in (403, 429):
            raise WallapopBlocked(f"HTTP {resp.status_code} do CDN do Wallapop")
        return resp


def proxy_sem_senha(url: str) -> str:
    """Proxy URL safe to show: any password becomes `***`."""
    return re.sub(r"(//[^:/@]+):[^@]*@", r"\1:***@", url)


class WallapopClient:
    def __init__(self, cfg: Config, sleep=time.sleep, gate=None):
        from curl_cffi import requests as curl_requests

        from app.limites import RequestGate

        self._cfg = cfg
        self._sleep = sleep
        # Process-wide request queue shared with the web panel; a private one
        # is only for standalone clients (tests, scripts).
        self._gate = gate or RequestGate(cfg.request_delay_min, cfg.request_delay_max, sleep=sleep)
        device_id = str(uuid.uuid4())
        mpid = str(-(uuid.uuid4().int >> 65))
        self._headers = build_headers(device_id, mpid)
        proxy = cfg.wallapop_proxy.strip()
        # The session proxy covers the API and the image CDN alike.
        self._session = curl_requests.Session(
            impersonate="chrome", proxies={"https": proxy, "http": proxy} if proxy else None
        )

    def imagens(self) -> _ImagensDoCdn:
        return _ImagensDoCdn(self._session, self._gate)

    def _request(self, url: str, params: dict[str, str]) -> dict:
        last_error: Exception | None = None
        for wait in _RETRY_WAITS:
            if wait:
                self._sleep(wait)
            # Retries are real requests and must be spaced too.
            self._gate.wait()
            try:
                resp = self._session.get(url, params=params, headers=self._headers, timeout=30)
            except Exception as exc:  # network error, timeout
                last_error = exc
                continue
            if resp.status_code in (403, 429):
                raise WallapopBlocked(f"HTTP {resp.status_code} do Wallapop")
            if resp.status_code >= 500:
                last_error = WallapopError(f"HTTP {resp.status_code}")
                continue
            # 404 is final; retrying would only burn the request budget.
            if resp.status_code == 404:
                raise WallapopNotFound(f"HTTP 404 em {url}")
            if resp.status_code != 200:
                raise WallapopError(f"HTTP {resp.status_code} inesperado")
            try:
                return resp.json()
            except Exception as exc:
                raise WallapopSchemaError(f"resposta nao é JSON: {exc}") from exc
        raise WallapopError(f"falha apos retries: {last_error}")

    def search_page(
        self, params: dict[str, str], next_page: str | None = None
    ) -> tuple[list[dict], str | None]:
        query = dict(params)
        if next_page:
            query["next_page"] = next_page
        raw = self._request(API_SEARCH, query)
        try:
            secao = raw["data"]["section"]
            raw_items = secao["payload"]["items"]
        except (KeyError, TypeError):
            raise WallapopSchemaError("busca sem data.section.payload.items") from None
        # Only the known section name ends the search; unknown sections continue.
        if secao.get("type") == _SECAO_DOS_PARECIDOS:
            return [], None
        items = [normalize_search_item(item) for item in raw_items]
        meta = raw.get("meta") or {}
        token = meta.get("next_page") or None
        if meta.get("next_section_type") == _SECAO_DOS_PARECIDOS:
            token = None
        return items, token

    def item_detail(self, item_id: str) -> dict:
        raw = self._request(API_ITEM.format(item_id=item_id), {})
        return normalize_detail(raw)

    def user_profile(self, user_id: str) -> dict:
        raw = self._request(API_USER.format(user_id=user_id), {})
        return normalize_user_profile(raw)

    def user_stats(self, user_id: str) -> dict:
        raw = self._request(API_USER_STATS.format(user_id=user_id), {})
        return normalize_user_stats(raw)
