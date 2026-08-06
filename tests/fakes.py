"""Dubles de teste com a mesma interface dos objetos reais."""
from app.wallapop.client import WallapopBlocked, WallapopError


def item(i: str, price: float = 250.0, **kw) -> dict:
    base = dict(id=i, title=f"iPhone 13 Pro {i}", description="", price=price,
                currency="EUR", reserved=False, shipping=True, refurbished=False,
                bumped=False, posted_at_ms=1784581520749, web_slug=f"slug-{i}",
                user_id="u1", city="Madrid", image_url="https://cdn/img.jpg")
    base.update(kw)
    return base


def detail(i: str, **kw) -> dict:
    # normalize_detail sempre emite shipping (None quando desconhecido), entao
    # o duble tambem emite: sem a chave, nenhum teste exercitava o ramo de
    # envio de apply_detail.
    base = dict(id=i, description="Perfecto estado, con caja y factura",
                attrs={"brand": "Apple", "model": "iPhone 13 Pro",
                       "storage_capacity": "128 GB", "condition": "Good condition"},
                shipping=True, views=10, favorites=2)
    base.update(kw)
    return base


class FakeWallapopClient:
    def __init__(self, pages=None, details=None):
        self.pages = pages or []      # list[list[dict]]
        self.details = details or {}  # id -> dict
        self.search_calls = []
        self.detail_calls = []
        self.raise_blocked = False

    def search_page(self, params, next_page=None):
        if self.raise_blocked:
            raise WallapopBlocked("HTTP 403")
        self.search_calls.append({"params": dict(params), "next_page": next_page})
        index = int(next_page) if next_page else 0
        items = self.pages[index] if index < len(self.pages) else []
        token = str(index + 1) if index + 1 < len(self.pages) else None
        return items, token

    def item_detail(self, item_id):
        self.detail_calls.append(item_id)
        if item_id in self.details:
            return self.details[item_id]
        raise WallapopError("detalhe indisponivel")


def verdict_dict(score=80, **kw) -> dict:
    base = dict(model_key="apple iphone 13 pro", storage="128gb",
                condition="Bom estado", defects=[], red_flags=[],
                fair_price=280.0, score=score,
                summary="preco abaixo da mediana, sem defeitos")
    base.update(kw)
    return base


class FakePool:
    """Mesma interface de ProviderPool.complete_json; respostas em ordem."""

    def __init__(self, responses):
        self.responses = list(responses)  # dict ou Exception
        self.calls = []
        self.chain_analyze = ["fake-analyze"]
        self.chain_confirm = ["fake-confirm"]

    def complete_json(self, chain, system, user, exclude=frozenset()):
        self.calls.append({"chain": list(chain), "exclude": set(exclude),
                           "user": user})
        result = self.responses.pop(0)
        if isinstance(result, Exception):
            raise result
        return result, chain[0]
