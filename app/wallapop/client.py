"""Cliente da API interna do Wallapop. Toda chamada ao Wallapop passa por aqui."""
from __future__ import annotations

import time
import uuid
from typing import Any

from app.config import Config

API_SEARCH = "https://api.wallapop.com/api/v3/search"
API_ITEM = "https://api.wallapop.com/api/v3/items/{item_id}"
# Perfil e contadores do vendedor. Sondados ao vivo em 03/09/2026: os dois
# respondem 200 sem autenticacao, com os mesmos headers da busca. Sao a UNICA
# fonte de `register_date` e de vendas concluidas — nem o item da busca nem o
# detalhe trazem qualquer coisa sobre o vendedor alem do `user_id`.
# `GET /api/v1/review.json/user/{id}/received`, citado na pesquisa de
# 06/08/2026 (docs/pesquisa/2026-08-06-wallapop-api-antibot.md:62), esta MORTO:
# devolve 404. Nao ressuscitar sem sondar de novo.
API_USER = "https://api.wallapop.com/api/v3/users/{user_id}"
API_USER_STATS = "https://api.wallapop.com/api/v3/users/{user_id}/stats"
_RETRY_WAITS = (0, 5, 15)


def build_headers(device_id: str, mpid: str) -> dict[str, str]:
    # Headers endurecidos com a identidade da sessao (deviceid/mpid), gerada
    # uma vez por instancia de WallapopClient e mantida estavel enquanto o
    # objeto existir (rotacao por sessao, nao por request).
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


# Medido em 26/11/2026: duas baselines seguiram o `next_page` para esta secao e
# coletaram ~27 mil acessorios cada, esgotando a cota de IA e o teto de paginas.
_SECAO_DOS_PARECIDOS = "similar_items_search_results"


class WallapopError(Exception):
    pass


class WallapopBlocked(WallapopError):
    pass


class WallapopSchemaError(WallapopError):
    pass


class WallapopNotFound(WallapopError):
    """404: o recurso NAO EXISTE MAIS, e isso e resposta, nao falha.

    Subclasse de WallapopError de proposito: `_fetch_detail_safe`
    (app/sweeps.py) captura WallapopError e pula o anuncio, e um 404 de item
    apagado tem de seguir sendo pulado como sempre foi. Quem quer distinguir
    (o perfil do vendedor, para gravar "conta sumiu" em vez de "nao consegui")
    captura a subclasse antes.
    """


def _shipping_tri(shipping: dict | None) -> bool | None:
    # Tres estados. "user_allows_shipping" e a escolha do vendedor e manda:
    # na fixture real ha itens com "item_is_shippable" verdadeiro e o vendedor
    # com envio desligado. "item_is_shippable" (capacidade da plataforma) so
    # entra como reserva, e a ausencia dos dois vira desconhecido (None),
    # nunca falso.
    if not isinstance(shipping, dict):
        return None
    if "user_allows_shipping" in shipping:
        return bool(shipping["user_allows_shipping"])
    if "item_is_shippable" in shipping:
        return bool(shipping["item_is_shippable"])
    return None


def atributos_de_veiculo(raw: dict[str, Any]) -> dict[str, Any]:
    """Ano, km, portas e coordenadas de um anuncio de carro ou moto.

    Viram parte de `listings.attrs` porque `raw` e `detail_raw` sao zerados
    pela faxina em poucos dias. Serve a busca (valor solto) e ao detalhe
    (`{"value": ...}`); a busca nao traz `doors`. Item sem `year` nem `km` nao
    e veiculo e nao ganha chave nenhuma.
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
    """`{"lat", "lon"}` do anuncio, ou vazio. Servem a distancia no alerta."""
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
        raise WallapopSchemaError(f"preco em formato inesperado: {exc}")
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
        # O payload CRU segue junto para ser guardado: a normalizacao de hoje
        # descarta campos que uma regra de amanha vai querer (taxonomia,
        # contadores, bandeiras novas da API), e sem o cru so um re-scrape os
        # traz de volta, ao preco do orcamento anti-ban.
        "raw": raw,
    }


def _extract_description(value: Any) -> str:
    # No detalhe do item, a API real embrulha a descricao em
    # {"original": "..."} (visto na fixture gravada), ao contrario do item
    # de busca, onde description ja vem como string solta. "translated" nao
    # foi observado, mas e tentado como fallback razoavel (mesmo padrao
    # de campo com nome traduzido usado em outras APIs de i18n).
    if isinstance(value, str):
        return value
    if isinstance(value, dict):
        return value.get("original") or value.get("translated") or ""
    return ""


def taxonomy_ids(item_bruto: dict[str, Any]) -> set[int]:
    # Base para o filtro local de categoria da fase 2 (carros): por ora so
    # existe e e testada, ninguem ainda filtra por ela.
    taxonomy = item_bruto.get("taxonomy") or []
    return {node["id"] for node in taxonomy if "id" in node}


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
    # O detalhe traz o preco embrulhado em {"cash": {...}}, formato diferente do
    # item de busca. E a leitura mais nova que existe do preco, e e ela que a
    # re-busca periodica de detalhe (T1.17) usa para corrigir o valor gravado.
    # Ausente vira None, nunca zero: "nao veio" nao e "de graca".
    preco = ((raw.get("price") or {}).get("cash") or {}).get("amount")
    try:
        preco = float(preco) if preco is not None else None
    except (TypeError, ValueError):
        preco = None
    attrs = {}
    for key in ("brand", "model", "storage_capacity", "color", "condition"):
        if attr(key):
            attrs[key] = str(attr(key))
    # O MENU DE ESTADO tem duas leituras, e as duas precisam sobreviver: `text`
    # e o que a pessoa le ("Como nuevo", "Lo ha dado todo") e `value` e o que o
    # codigo compara (`as_good_as_new`, `has_given_it_all`).
    #
    # Guardar so o texto deixava MORTA a unica porta que cruza a declaracao de
    # DEFEITO do vendedor com a descricao (`declarou_defeito`, em
    # app/products/base.py): nenhuma string de exibicao casa com o valor de
    # maquina, entao a porta nunca abria e o anuncio que o proprio vendedor
    # marcou como defeituoso seguia "excelente", com bonus na nota.
    #
    # Chave DEDICADA em vez de trocar o conteudo de `condition`: quem exibe
    # (`listings.condition`, a linha de specs do painel) continua com a frase em
    # espanhol, e quem decide passa a ter o valor fechado. Um so campo obrigaria
    # a escolher entre um painel ilegivel e uma porta morta.
    if valor_de_maquina("condition"):
        attrs["condition_value"] = str(valor_de_maquina("condition"))
    attrs.update(coordenadas(raw))
    attrs.update(atributos_de_veiculo(raw))
    try:
        views = int(counters.get("views") or 0)
        favorites = int(counters.get("favorites") or 0)
    except (ValueError, TypeError):
        raise WallapopSchemaError("contadores em formato inesperado")
    return {
        "id": str(raw["id"]),
        "description": _extract_description(raw.get("description")),
        "attrs": attrs,
        "shipping": _shipping_tri(raw.get("shipping")),
        "price": preco,
        "views": views,
        "favorites": favorites,
        # Mesma regra do item de busca, e aqui pesa mais: o detalhe e a
        # requisicao cara, e `attrs` guarda so cinco chaves do
        # `type_attributes` inteiro.
        "raw": raw,
    }


def _contador(counters: Any, tipo: str) -> int | None:
    """Le um contador da lista `counters` do /stats.

    A API entrega LISTA de {"type", "value"}, e nao objeto: `counters["sells"]`
    levanta TypeError contra o payload real. Ausente devolve None, nunca zero —
    "a API nao disse" e "nunca vendeu" sao coisas diferentes, e e justamente
    sobre o zero que a regra do vendedor suspeito decide.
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
        # Milissegundos de epoch, mesmo formato do `created_at` do item. Fica
        # CRU aqui e vira datetime em quem grava: normalizar fuso no cliente
        # espalharia a regra de tempo por dois modulos.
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
        # `sells` (vendas concluidas), e nao `publish` (anuncios publicados):
        # golpista publica muito e vende zero, entao contar publicacao mediria
        # exatamente o lado errado.
        "vendas": _contador(counters, "sells"),
        "avaliacoes": _contador(counters, "reviews"),
        "denuncias": _contador(counters, "reports_received"),
        "nota": nota,
        "raw": raw,
    }


class WallapopClient:
    def __init__(self, cfg: Config, sleep=time.sleep, gate=None):
        from curl_cffi import requests as curl_requests

        from app.limites import RequestGate

        self._cfg = cfg
        self._sleep = sleep
        # A FILA UNICA do processo. Sem ela, cada cliente espacava por conta
        # propria e a soma do worker com a previa do painel chegava no Wallapop
        # mais rapido do que qualquer um dos dois sozinho. O `gate` injetado e o
        # compartilhado (`app.state.gate`); o proprio so existe para o cliente
        # avulso de um teste ou de um script.
        self._gate = gate or RequestGate(cfg.request_delay_min,
                                         cfg.request_delay_max, sleep=sleep)
        device_id = str(uuid.uuid4())
        mpid = str(-(uuid.uuid4().int >> 65))
        self._headers = build_headers(device_id, mpid)
        self._session = curl_requests.Session(impersonate="chrome")

    def _request(self, url: str, params: dict[str, str]) -> dict:
        last_error: Exception | None = None
        for wait in _RETRY_WAITS:
            if wait:
                self._sleep(wait)
            # Cada TENTATIVA pede a vez: uma retentativa e uma requisicao de
            # verdade e conta no espacamento como qualquer outra.
            self._gate.wait()
            try:
                resp = self._session.get(url, params=params,
                                         headers=self._headers, timeout=30)
            except Exception as exc:  # rede caiu, timeout, etc
                last_error = exc
                continue
            if resp.status_code in (403, 429):
                raise WallapopBlocked(f"HTTP {resp.status_code} do Wallapop")
            if resp.status_code >= 500:
                last_error = WallapopError(f"HTTP {resp.status_code}")
                continue
            # 404 e definitivo: retentar so gastaria tres vezes o orcamento
            # anti-ban para ouvir a mesma coisa.
            if resp.status_code == 404:
                raise WallapopNotFound(f"HTTP 404 em {url}")
            if resp.status_code != 200:
                raise WallapopError(f"HTTP {resp.status_code} inesperado")
            try:
                return resp.json()
            except Exception as exc:
                raise WallapopSchemaError(f"resposta nao é JSON: {exc}")
        raise WallapopError(f"falha apos retries: {last_error}")

    def search_page(self, params: dict[str, str],
                    next_page: str | None = None) -> tuple[list[dict], str | None]:
        query = dict(params)
        if next_page:
            query["next_page"] = next_page
        raw = self._request(API_SEARCH, query)
        try:
            secao = raw["data"]["section"]
            raw_items = secao["payload"]["items"]
        except (KeyError, TypeError):
            raise WallapopSchemaError("busca sem data.section.payload.items")
        # Acabados os resultados, vem os "parecidos": para quem varre, a busca
        # terminou. So o nome conhecido corta; secao desconhecida segue.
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
