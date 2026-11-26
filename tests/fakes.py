"""Dubles de teste com a mesma interface dos objetos reais."""
import base64
import json
import re

from app.ai.score import SCORE_VERSION
from app.wallapop.client import (
    WallapopBlocked,
    WallapopError,
    WallapopNotFound,
)


def token_de_cursor(remaining: int | None = None) -> str:
    """Um cursor JWT como o do `/search/section`, sem assinatura de verdade.

    `app.wallapop.cursor` le o segundo segmento sem validar nada, entao o duble
    so precisa do corpo em base64url. E dele que sai o `remaining_documents`
    que a varredura persiste em `Search.total_remoto`.
    """
    pointers = ({"ORGANIC": {"remaining_documents": remaining}}
                if remaining is not None else {})
    corpo = {"params": {"nextPageParams": {"pointers": pointers}}}
    cabeca = base64.urlsafe_b64encode(b'{"alg":"HS256"}').rstrip(b"=").decode()
    meio = base64.urlsafe_b64encode(
        json.dumps(corpo).encode()).rstrip(b"=").decode()
    return f"{cabeca}.{meio}.assinatura-falsa"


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
    # `price` acompanha `normalize_detail`, que tambem o emite (None quando o
    # payload nao traz): e ele que corrige o preco na re-busca de detalhe.
    base = dict(id=i, description="Perfecto estado, con caja y factura",
                attrs={"brand": "Apple", "model": "iPhone 13 Pro",
                       "storage_capacity": "128 GB", "condition": "Good condition"},
                shipping=True, views=10, favorites=2, price=None)
    base.update(kw)
    return base


class FakeWallapopClient:
    def __init__(self, pages=None, details=None, tokens=None,
                 sellers=None, seller_stats=None):
        self.pages = pages or []      # list[list[dict]]
        self.details = details or {}  # id -> dict
        self.sellers = sellers or {}        # user_id -> perfil normalizado
        self.seller_stats = seller_stats or {}  # user_id -> stats normalizados
        # token devolvido por cada pagina; sem isto o duble usa o proprio
        # indice como token. Quem quer exercitar o cursor de verdade (total
        # remoto, retomada) passa `token_de_cursor(...)` aqui.
        self.tokens = tokens
        self.search_calls = []
        self.detail_calls = []
        self.seller_calls = []
        self.seller_stats_calls = []
        self.raise_blocked = False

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

    def item_detail(self, item_id):
        self.detail_calls.append(item_id)
        if item_id in self.details:
            return self.details[item_id]
        raise WallapopError("detalhe indisponivel")

    # Vendedor DESCONHECIDO por padrao (WallapopNotFound), e nao um perfil
    # inventado: assim toda varredura testada exercita o caminho em que a
    # coleta nao respondeu, que e o caminho que nunca pode calar um alerta.
    # Quem testa o carimbo enche `sellers`/`seller_stats`.
    def user_profile(self, user_id):
        self.seller_calls.append(user_id)
        if user_id in self.sellers:
            return self.sellers[user_id]
        raise WallapopNotFound("404")

    def user_stats(self, user_id):
        self.seller_stats_calls.append(user_id)
        return self.seller_stats.get(user_id, {
            "vendas": None, "avaliacoes": None, "denuncias": None,
            "nota": None, "raw": {}})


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
        analysis.score_version = SCORE_VERSION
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
        # vazia por padrao: so quem testa a segunda olhada a liga
        self.chain_olhada = []
        # cota por modelo, so para quem testa a espera adaptativa da
        # confirmacao premium (T1.14): lista de {"model", "used", "rpd"},
        # mesmo formato de ProviderPool.quotas_today. Vazio por padrao, que e
        # "sem juiz configurado" (nunca espera).
        self._quotas = quotas or []

    def complete_json(self, chain, system, user, exclude=frozenset(),
                      response_schema=None, imagens=(), reserva=0):
        self.calls.append({"chain": list(chain), "exclude": set(exclude),
                           "user": user, "schema": response_schema,
                           "imagens": list(imagens), "reserva": reserva,
                           "ids": re.findall(r"### id=(\S+)", user)})
        result = self.responses.pop(0)
        if isinstance(result, Exception):
            raise result
        return result, chain[0]

    def quotas_today(self):
        return self._quotas
