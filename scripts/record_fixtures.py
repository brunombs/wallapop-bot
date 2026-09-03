"""Grava fixtures reais da API do Wallapop para os testes.

Uso: .venv/bin/python scripts/record_fixtures.py
Faz 4 chamadas reais (1 busca, 1 detalhe, 1 perfil de vendedor, 1 stats). A
busca grava a pagina inteira (sem cortar para 5 itens), so trunca descricao e
imagens por item para nao inflar o arquivo. Rodar de novo so quando o contrato
da API mudar.

O perfil do vendedor sai do `user_id` do primeiro item da busca, e a foto dele
e DESCARTADA antes de gravar: nenhum teste le a imagem, e ela e o unico campo
do payload que carrega o rosto de uma pessoa real para dentro do repositorio.
"""
from __future__ import annotations

import base64
import json
import sys
import time
import uuid
from pathlib import Path

from curl_cffi import requests

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app.wallapop.client import build_headers  # noqa: E402

# Identidade de sessao gerada uma vez por execucao do script, igual ao que o
# WallapopClient faz por instancia.
HEADERS = build_headers(str(uuid.uuid4()), str(-(uuid.uuid4().int >> 65)))
PARAMS = {
    "source": "search_box",
    "keywords": "iphone 13 pro",
    "min_sale_price": "150",
    "max_sale_price": "300",
    "order_by": "newest",
    "latitude": "40.4168",
    "longitude": "-3.7038",
    "time_filter": "today",
}
OUT = Path(__file__).resolve().parent.parent / "tests" / "fixtures"


def _remaining_documents(next_page: str) -> int | None:
    """Decodifica o segundo segmento do JWT (sem checar assinatura) e
    devolve pointers.ORGANIC.remaining_documents, se der para achar.
    """
    try:
        segment = next_page.split(".")[1]
        segment += "=" * (-len(segment) % 4)
        payload = json.loads(base64.urlsafe_b64decode(segment))
        pointers = payload["params"]["nextPageParams"]["pointers"]
        return pointers["ORGANIC"]["remaining_documents"]
    except Exception:
        return None


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    session = requests.Session(impersonate="chrome")
    resp = session.get("https://api.wallapop.com/api/v3/search",
                       params=PARAMS, headers=HEADERS, timeout=30)
    resp.raise_for_status()
    data = resp.json()
    items = data["data"]["section"]["payload"]["items"]
    for item in items:
        if isinstance(item.get("description"), str):
            item["description"] = item["description"][:300]
        item["images"] = item.get("images", [])[:1]
    data["data"]["section"]["payload"]["items"] = items
    (OUT / "search_page_full.json").write_text(
        json.dumps(data, ensure_ascii=False, indent=1))
    next_page = (data.get("meta") or {}).get("next_page")
    remaining = _remaining_documents(next_page) if next_page else None
    print(f"busca: {len(items)} itens, next_page presente: {bool(next_page)}, "
          f"remaining_documents: {remaining}")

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

    # Percorre os itens ate achar um vendedor que ainda existe. Conta apagada
    # ou banida devolve 404, e isso NAO e raro: o vendedor do primeiro item da
    # fixture gravada em 06/08/2026 ja tinha sumido em 03/09/2026.
    user_id = None
    for candidato in [i["user_id"] for i in items if i.get("user_id")]:
        time.sleep(3)
        resp = session.get(f"https://api.wallapop.com/api/v3/users/{candidato}",
                           headers=HEADERS, timeout=30)
        if resp.status_code == 200:
            user_id, perfil = candidato, resp.json()
            break
        print(f"vendedor {candidato}: HTTP {resp.status_code}, tentando o proximo")
    if user_id is None:
        raise SystemExit("nenhum vendedor da pagina respondeu 200")
    time.sleep(3)
    resp = session.get(f"https://api.wallapop.com/api/v3/users/{user_id}/stats",
                       headers=HEADERS, timeout=30)
    resp.raise_for_status()
    for payload, arquivo in ((perfil, "user_profile.json"),
                             (resp.json(), "user_stats.json")):
        payload.pop("image", None)
        (OUT / arquivo).write_text(
            json.dumps(payload, ensure_ascii=False, indent=1))
    print(f"vendedor gravado: {user_id}")


if __name__ == "__main__":
    main()
