"""Test doubles with the same interface as the real objects."""

import base64
import json
import re

import httpx

from app.ai.score import SCORE_VERSION
from app.wallapop.client import (
    WallapopBlocked,
    WallapopError,
    WallapopNotFound,
)


def token_de_cursor(remaining: int | None = None) -> str:
    """A JWT cursor like the one from `/search/section`, without a real signature.

    `app.wallapop.cursor` reads the second segment without validating it, so the
    double only needs a base64url body carrying `remaining_documents`.
    """
    pointers = {"ORGANIC": {"remaining_documents": remaining}} if remaining is not None else {}
    corpo = {"params": {"nextPageParams": {"pointers": pointers}}}
    cabeca = base64.urlsafe_b64encode(b'{"alg":"HS256"}').rstrip(b"=").decode()
    meio = base64.urlsafe_b64encode(json.dumps(corpo).encode()).rstrip(b"=").decode()
    return f"{cabeca}.{meio}.assinatura-falsa"


def item(i: str, price: float = 250.0, **kw) -> dict:
    base = dict(
        id=i,
        title=f"iPhone 13 Pro {i}",
        description="",
        price=price,
        currency="EUR",
        reserved=False,
        shipping=True,
        refurbished=False,
        bumped=False,
        posted_at_ms=1784581520749,
        web_slug=f"slug-{i}",
        user_id="u1",
        city="Madrid",
        image_url="https://cdn/img.jpg",
    )
    base.update(kw)
    return base


def detail(i: str, **kw) -> dict:
    # normalize_detail always emits shipping and price (None when unknown), so the
    # double does too; otherwise the shipping branch of apply_detail goes untested.
    base = dict(
        id=i,
        description="Perfecto estado, con caja y factura",
        attrs={
            "brand": "Apple",
            "model": "iPhone 13 Pro",
            "storage_capacity": "128 GB",
            "condition": "Good condition",
        },
        shipping=True,
        views=10,
        favorites=2,
        price=None,
    )
    base.update(kw)
    return base


class FakeWallapopClient:
    def __init__(self, pages=None, details=None, tokens=None, sellers=None, seller_stats=None):
        self.pages = pages or []  # list[list[dict]]
        self.details = details or {}  # id -> dict
        self.sellers = sellers or {}  # user_id -> normalized profile
        self.seller_stats = seller_stats or {}  # user_id -> normalized stats
        # token returned by each page; without it the double uses the page index.
        # Pass `token_de_cursor(...)` to exercise the real cursor (remote total, resume).
        self.tokens = tokens
        self.search_calls = []
        self.detail_calls = []
        self.seller_calls = []
        self.seller_stats_calls = []
        self.raise_blocked = False
        self.cdn = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(404)))

    def _indice(self, next_page) -> int:
        if not next_page:
            return 0
        if self.tokens and next_page in self.tokens:
            return self.tokens.index(next_page) + 1
        return int(next_page)

    def search_page(self, params, next_page=None):
        if self.raise_blocked:
            raise WallapopBlocked("HTTP 403")
        self.search_calls.append({"params": dict(params), "next_page": next_page})
        index = self._indice(next_page)
        items = self.pages[index] if index < len(self.pages) else []
        if index + 1 >= len(self.pages):
            token = None
        elif self.tokens:
            token = self.tokens[index]
        else:
            token = str(index + 1)
        return items, token

    def imagens(self):
        # The image CDN is not reachable in tests; tests that need it pass their own.
        return self.cdn

    def item_detail(self, item_id):
        self.detail_calls.append(item_id)
        if item_id in self.details:
            return self.details[item_id]
        raise WallapopError("detalhe indisponivel")

    # Unknown seller by default (WallapopNotFound): every tested sweep goes through
    # the path where seller collection failed, which must never silence an alert.
    # Fill `sellers`/`seller_stats` to test the seller badge.
    def user_profile(self, user_id):
        self.seller_calls.append(user_id)
        if user_id in self.sellers:
            return self.sellers[user_id]
        raise WallapopNotFound("404")

    def user_stats(self, user_id):
        self.seller_stats_calls.append(user_id)
        return self.seller_stats.get(
            user_id,
            {"vendas": None, "avaliacoes": None, "denuncias": None, "nota": None, "raw": {}},
        )


def extraido(listing_id: str, **kw) -> dict:
    """One object of the batch response, keyed by listing id."""
    base = dict(id=listing_id, is_target=True, confidence=0.9)
    base.update(kw)
    return base


def nota_fixa(valor: int):
    """Fixed score: the real one comes from app/ai/score.py; here we test the orchestration."""

    def pontuar(_session, _cfg, _listing, analysis):
        analysis.score = valor
        analysis.score_version = SCORE_VERSION

    return pontuar


class FakePool:
    """Same interface as ProviderPool.complete_json; replies in order.

    Extraction is batched, so a useful reply is a list of objects. The double
    records the batch ids (parsed from the prompt by the `### id=` separator) so
    tests can check the batching.
    """

    def __init__(self, responses, quotas=None):
        self.responses = list(responses)  # list/dict or Exception
        self.calls = []
        self.chain_analyze = ["fake-analyze"]
        # per-model quota, same shape as ProviderPool.quotas_today
        self._quotas = quotas or []

    def complete_json(
        self,
        chain,
        system,
        user,
        exclude=frozenset(),
        response_schema=None,
        rotulo=None,
        anuncios=0,
        max_saida=None,
    ):
        self.calls.append(
            {
                "chain": list(chain),
                "exclude": set(exclude),
                "user": user,
                "schema": response_schema,
                "rotulo": rotulo,
                "anuncios": anuncios,
                "max_saida": max_saida,
                "ids": re.findall(r"### id=(\S+)", user),
            }
        )
        result = self.responses.pop(0)
        if isinstance(result, Exception):
            raise result
        return result, chain[0]

    def quotas_today(self):
        return self._quotas
