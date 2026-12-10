"""Decodifica o cursor JWT de paginação (base64url do 2º segmento, sem segredo).

Ausência vira None, nunca 0: 'não sei o total' e 'total zero' são estados
diferentes e o painel precisa distinguir (ADR 0024 da OLX).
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


def remaining_documents(token: str | None) -> int | None:
    valor = (((_next_page_params(token).get("pointers")) or {}).get("ORGANIC") or {}).get(
        "remaining_documents"
    )
    return int(valor) if isinstance(valor, (int, float)) else None


def items_count(token: str | None) -> int | None:
    valor = _next_page_params(token).get("items_count")
    return int(valor) if isinstance(valor, (int, float)) else None
