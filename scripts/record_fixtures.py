"""Grava fixtures reais da API do Wallapop para os testes.

Uso: .venv/bin/python scripts/record_fixtures.py
Faz 2 chamadas reais (1 busca, 1 detalhe), corta para 5 itens e trunca
descricoes. Rodar de novo so quando o contrato da API mudar.
"""
from __future__ import annotations

import json
import time
from pathlib import Path

from curl_cffi import requests

HEADERS = {
    "Accept": "application/json",
    "Accept-Language": "es-ES,es;q=0.9",
    "X-DeviceOS": "0",
}
PARAMS = {
    "source": "search_box",
    "keywords": "iphone 13 pro",
    "min_sale_price": "150",
    "max_sale_price": "300",
    "order_by": "newest",
    "latitude": "40.4168",
    "longitude": "-3.7038",
}
OUT = Path(__file__).resolve().parent.parent / "tests" / "fixtures"


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    session = requests.Session(impersonate="chrome")
    resp = session.get("https://api.wallapop.com/api/v3/search",
                       params=PARAMS, headers=HEADERS, timeout=30)
    resp.raise_for_status()
    data = resp.json()
    items = data["data"]["section"]["payload"]["items"][:5]
    for item in items:
        if isinstance(item.get("description"), str):
            item["description"] = item["description"][:300]
        item["images"] = item.get("images", [])[:1]
    data["data"]["section"]["payload"]["items"] = items
    (OUT / "search_page.json").write_text(
        json.dumps(data, ensure_ascii=False, indent=1))
    print(f"busca: {len(items)} itens, next_page presente: "
          f"{bool((data.get('meta') or {}).get('next_page'))}")

    time.sleep(3)
    item_id = items[0]["id"]
    resp = session.get(f"https://api.wallapop.com/api/v3/items/{item_id}",
                       headers=HEADERS, timeout=30)
    resp.raise_for_status()
    detail = resp.json()
    if isinstance(detail.get("description"), str):
        detail["description"] = detail["description"][:500]
    detail["images"] = detail.get("images", [])[:1]
    (OUT / "item_detail.json").write_text(
        json.dumps(detail, ensure_ascii=False, indent=1))
    print(f"detalhe gravado: {item_id}")


if __name__ == "__main__":
    main()
