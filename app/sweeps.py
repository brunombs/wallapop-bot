"""Varreduras: baseline silenciosa, incremental (para no conhecido) e completa diaria."""
from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.ai.stats import model_key_heuristic
from app.config import Config
from app.db import utcnow
from app.models import Analysis, Listing, PricePoint, Search
from app.wallapop.client import WallapopBlocked, WallapopError
from app.wallapop.urlmap import params_for_sweep

_STOP_AFTER_KNOWN = 5


@dataclass
class SweepResult:
    pages: int = 0
    new: int = 0
    drops: int = 0
    gone: int = 0
    completed: bool = False


def _posted_at(ms: int | None) -> datetime | None:
    if not ms:
        return None
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).replace(tzinfo=None)


def _envio(atual: bool | None, novo: bool | None) -> bool | None:
    """Envio novo so sobrescreve o gravado quando e conhecido.

    None nao e uma afirmacao de que o vendedor desligou o envio, e sim a
    ausencia do dict "shipping" no payload: nesse caso o valor que ja se
    conhece (da busca anterior ou do detalhe do item) vale mais que o vazio.
    Valor conhecido sempre manda, inclusive de verdadeiro para falso, que e
    como um envio desligado depois da publicacao se corrige. A regra vale nos
    dois sentidos, busca e detalhe, para nenhum dos dois apagar o outro.
    """
    return atual if novo is None else novo


def has_pending_analysis(session: Session, listing_id: str) -> bool:
    row = session.execute(select(Analysis.id).where(
        Analysis.listing_id == listing_id,
        Analysis.status == "pending")).first()
    return row is not None


def upsert_listing(session: Session, search: Search,
                   item: dict) -> tuple[Listing, bool, float | None]:
    listing = session.get(Listing, item["id"])
    if listing is None:
        listing = Listing(
            id=item["id"], search_id=search.id, title=item["title"],
            description=item["description"], price=item["price"],
            currency=item["currency"],
            model_key=model_key_heuristic(item["title"], {}),
            shipping=item["shipping"], refurbished=item["refurbished"],
            reserved=item["reserved"], city=item["city"],
            seller_id=item["user_id"],
            web_url=(f"https://es.wallapop.com/item/{item['web_slug']}"
                     if item["web_slug"] else ""),
            image_url=item["image_url"],
            posted_at=_posted_at(item["posted_at_ms"]),
        )
        session.add(listing)
        session.add(PricePoint(listing_id=listing.id, price=item["price"]))
        return listing, True, None
    prev_price: float | None = None
    if round(listing.price, 2) != round(item["price"], 2):
        prev_price = listing.price
        listing.price = item["price"]
        session.add(PricePoint(listing_id=listing.id, price=item["price"]))
    listing.title = item["title"]
    listing.reserved = item["reserved"]
    # Envio e reavaliado a cada varredura (o vendedor pode liga-lo ou
    # desliga-lo depois de publicar, e valores gravados por leitura antiga
    # do campo so se corrigem aqui).
    listing.shipping = _envio(listing.shipping, item["shipping"])
    listing.last_seen_at = utcnow()
    if listing.status == "gone":
        listing.status = "active"
    return listing, False, prev_price


def apply_detail(listing: Listing, detail: dict) -> None:
    if detail.get("description"):
        listing.description = detail["description"]
    listing.attrs = json.dumps(detail["attrs"], ensure_ascii=False)
    listing.shipping = _envio(listing.shipping, detail.get("shipping"))
    listing.condition = detail["attrs"].get("condition") or listing.condition
    listing.views = detail["views"]
    listing.favorites = detail["favorites"]
    better = model_key_heuristic(listing.title, detail["attrs"])
    if better:
        listing.model_key = better
    listing.detail_fetched = True


def _fetch_detail_safe(client, listing_id: str) -> dict | None:
    try:
        return client.item_detail(listing_id)
    except WallapopBlocked:
        raise
    except WallapopError:
        return None


def run_baseline(sf, client, search_id: int, cfg: Config) -> SweepResult:
    with sf() as s:
        search = s.get(Search, search_id)
        params = params_for_sweep(json.loads(search.api_params), incremental=False)
    result = SweepResult()
    next_page = None
    while result.pages < cfg.max_pages:
        items, next_page = client.search_page(params, next_page)
        result.pages += 1
        with sf() as s:
            search = s.get(Search, search_id)
            for it in items:
                _, created, _ = upsert_listing(s, search, it)
                result.new += int(created)
            s.commit()
        if not items or not next_page:
            result.completed = True
            break
    with sf() as s:
        s.get(Search, search_id).baseline_done = True
        s.commit()
    return result


def run_incremental(sf, client, search_id: int, cfg: Config) -> list[str]:
    with sf() as s:
        search = s.get(Search, search_id)
        params = params_for_sweep(json.loads(search.api_params), incremental=True)
    new_ids: list[str] = []
    known_streak = 0
    details_left = cfg.detail_budget_per_cycle
    next_page = None
    pages = 0
    while pages < cfg.max_pages and known_streak < _STOP_AFTER_KNOWN:
        items, next_page = client.search_page(params, next_page)
        pages += 1
        to_fetch: list[str] = []
        with sf() as s:
            search = s.get(Search, search_id)
            for it in items:
                listing, created, _ = upsert_listing(s, search, it)
                if created:
                    known_streak = 0
                    new_ids.append(listing.id)
                    if details_left > 0:
                        details_left -= 1
                        to_fetch.append(listing.id)
                    if not has_pending_analysis(s, listing.id):
                        s.add(Analysis(listing_id=listing.id, trigger="new",
                                       price_at=listing.price))
                elif not it["bumped"]:
                    known_streak += 1
                    if known_streak >= _STOP_AFTER_KNOWN:
                        break
            search.last_incremental_at = utcnow()
            s.commit()
        fetched: dict[str, dict] = {}
        for listing_id in to_fetch:
            det = _fetch_detail_safe(client, listing_id)
            if det is not None:
                fetched[listing_id] = det
        if fetched:
            with sf() as s:
                for listing_id, det in fetched.items():
                    apply_detail(s.get(Listing, listing_id), det)
                s.commit()
        if not items or not next_page:
            break
    return new_ids


def run_full_sweep(sf, client, search_id: int, cfg: Config) -> SweepResult:
    with sf() as s:
        search = s.get(Search, search_id)
        params = params_for_sweep(json.loads(search.api_params), incremental=False)
        drop_threshold = search.price_drop_pct
    result = SweepResult()
    seen: set[str] = set()
    details_left = cfg.detail_budget_per_cycle
    next_page = None
    while result.pages < cfg.max_pages:
        items, next_page = client.search_page(params, next_page)
        result.pages += 1
        to_fetch: list[str] = []
        with sf() as s:
            search = s.get(Search, search_id)
            for it in items:
                listing, created, prev_price = upsert_listing(s, search, it)
                seen.add(listing.id)
                if created:
                    result.new += 1
                    if details_left > 0:
                        details_left -= 1
                        to_fetch.append(listing.id)
                    if not has_pending_analysis(s, listing.id):
                        s.add(Analysis(listing_id=listing.id, trigger="new",
                                       price_at=listing.price))
                elif prev_price:
                    drop_pct = 100 * (prev_price - listing.price) / prev_price
                    if (drop_pct >= drop_threshold
                            and not has_pending_analysis(s, listing.id)):
                        s.add(Analysis(listing_id=listing.id, trigger="price_drop",
                                       price_at=listing.price))
                        result.drops += 1
            s.commit()
        fetched: dict[str, dict] = {}
        for listing_id in to_fetch:
            det = _fetch_detail_safe(client, listing_id)
            if det is not None:
                fetched[listing_id] = det
        if fetched:
            with sf() as s:
                for listing_id, det in fetched.items():
                    apply_detail(s.get(Listing, listing_id), det)
                s.commit()
        if not items or not next_page:
            result.completed = True
            break
    with sf() as s:
        search = s.get(Search, search_id)
        if result.completed:
            active_ids = set(s.execute(select(Listing.id).where(
                Listing.search_id == search_id,
                Listing.status == "active")).scalars())
            for listing_id in active_ids - seen:
                s.get(Listing, listing_id).status = "gone"
                result.gone += 1
        search.last_full_sweep_at = utcnow()
        s.commit()
    return result
