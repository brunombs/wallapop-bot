"""Dubles de teste com a mesma interface dos objetos reais."""
import re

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


def extraido(listing_id: str, **kw) -> dict:
    """Um objeto da resposta do lote, indexado pelo id do anuncio."""
    base = dict(id=listing_id, is_target=True, confidence=0.9)
    base.update(kw)
    return base


def nota_fixa(valor: int):
    """A nota de verdade vem da estatistica (app/ai/score.py); aqui ela e fixa
    porque o que se testa e a ORQUESTRACAO, nao a regua de preco."""
    def pontuar(_session, _cfg, _listing, analysis):
        analysis.score = valor
    return pontuar


class FakePool:
    """Mesma interface de ProviderPool.complete_json; respostas em ordem.

    A extracao e em LOTE, entao a resposta util aqui e uma lista de objetos. O
    duble ainda guarda os ids do lote (lidos do proprio prompt, pelo separador
    `### id=`), que e como os testes conferem o fatiamento sem espiar o modulo.
    """

    def __init__(self, responses, quotas=None):
        self.responses = list(responses)  # list/dict ou Exception
        self.calls = []
        self.chain_analyze = ["fake-analyze"]
        self.chain_confirm = ["fake-confirm"]
        # cota por modelo, so para quem testa a espera adaptativa da
        # confirmacao premium (T1.14): lista de {"model", "used", "rpd"},
        # mesmo formato de ProviderPool.quotas_today. Vazio por padrao, que e
        # "sem juiz configurado" (nunca espera).
        self._quotas = quotas or []

    def complete_json(self, chain, system, user, exclude=frozenset(),
                      response_schema=None):
        self.calls.append({"chain": list(chain), "exclude": set(exclude),
                           "user": user, "schema": response_schema,
                           "ids": re.findall(r"### id=(\S+)", user)})
        result = self.responses.pop(0)
        if isinstance(result, Exception):
            raise result
        return result, chain[0]

    def quotas_today(self):
        return self._quotas
