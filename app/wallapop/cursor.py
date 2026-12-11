"""Decode the pagination cursor, a JWT whose payload is unsigned base64url.

Missing values become None, never 0: "unknown total" and "zero" differ.
"""

from __future__ import annotations

import base64
import json


def decode(token: str | None) -> dict | None:
    if not token or token.count(".") < 2:
        return None
    corpo = token.split(".")[1]
    corpo += "=" * (-len(corpo) % 4)
    try:
        return json.loads(base64.urlsafe_b64decode(corpo))
    except (ValueError, UnicodeDecodeError):
        return None


def _next_page_params(token: str | None) -> dict:
    payload = decode(token) or {}
    return ((payload.get("params") or {}).get("nextPageParams")) or {}


# The API renamed the pointer from ORGANIC to ORGANIC_KEYWORDS; accept both.
_PONTEIROS = ("ORGANIC_KEYWORDS", "ORGANIC")


def remaining_documents(token: str | None) -> int | None:
    ponteiros = _next_page_params(token).get("pointers") or {}
    for nome in _PONTEIROS:
        valor = (ponteiros.get(nome) or {}).get("remaining_documents")
        if isinstance(valor, (int, float)):
            return int(valor)
    return None
