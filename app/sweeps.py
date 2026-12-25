"""Sweeps: silent baseline, incremental (stops at known items) and daily full sweep."""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from sqlalchemy import exists, func, or_, select, update
from sqlalchemy.orm import Session, aliased

from app.ai.analyze import (
    PriceDropWork,
    finish_price_drops,
    notificar_vinculo_novo,
    prepare_price_drop,
    reavaliar_anuncio,
    veredito_em_sql,
)
from app.assistente import no_idioma_do_dono
from app.config import Config
from app.db import utcnow
from app.i18n import _
from app.models import Analysis, Listing, ListingSearch, PricePoint, Search
from app.products import get_profile
from app.products.base import (
    VEREDITO_FORA_DO_ESCOPO,
    VEREDITO_SEM_PALAVRA,
    VEREDITO_TITULO_NOVO,
    sem_palavra_do_produto,
)
from app.telegram import notify_ops
from app.wallapop import cursor as cursor_api
from app.wallapop.client import WallapopBlocked, WallapopError
from app.wallapop.urlmap import params_for_sweep

log = logging.getLogger(__name__)

_STOP_AFTER_KNOWN = 5


# Active listings whose detail is older than this get re-fetched by the full
# sweep, since views, favorites and price go stale.
REDETALHE_DIAS = 7

# Older cursors are dropped: pagination tokens expire, and a sweep left half
# done for days no longer proves coverage.
VALIDADE_DO_CURSOR_H = 24


def _bate(heartbeat) -> None:
    """Heartbeat between requests.

    A healthy full sweep can exceed the 600 s watchdog through request spacing
    alone, so this runs after every page and every detail.
    """
    if heartbeat is not None:
        heartbeat()


@dataclass
class SweepResult:
    pages: int = 0
    new: int = 0
    drops: int = 0
    gone: int = 0
    completed: bool = False


class SearchConfigError(ValueError):
    """A stored search config cannot be turned into API params."""


def _params_da_busca(search: Search, *, incremental: bool) -> dict[str, str]:
    """Decode `api_params`, rejecting malformed values before they reach the client."""
    try:
        params = json.loads(search.api_params)
    except (json.JSONDecodeError, TypeError) as exc:
        raise SearchConfigError("api_params nao e JSON valido") from exc
    if not isinstance(params, dict):
        raise SearchConfigError("api_params precisa ser um objeto JSON")
    return params_for_sweep(params, incremental=incremental)


_ATTRS_DE_VEICULO = ("ano", "km", "portas", "lat", "lon")


def _attrs_gravados(listing: Listing) -> dict:
    try:
        dados = json.loads(listing.attrs or "{}")
    except (TypeError, ValueError):
        return {}
    return dados if isinstance(dados, dict) else {}


def _attrs_do_item(item: dict) -> dict:
    """Search-result fields worth keeping in `listings.attrs`."""
    return {**(item.get("coordenadas") or {}), **(item.get("veiculo") or {})}


def _posted_at(ms: int | None) -> datetime | None:
    if not ms:
        return None
    return datetime.fromtimestamp(ms / 1000, tz=UTC).replace(tzinfo=None)


def _envio(atual: bool | None, novo: bool | None) -> bool | None:
    """Only a known shipping value overwrites the stored one.

    None means the payload had no "shipping" dict, not that shipping was turned
    off, so it must not erase what the search or the detail already said.
    """
    return atual if novo is None else novo


def has_pending_analysis(session: Session, listing_id: str) -> bool:
    row = session.execute(
        select(Analysis.id).where(Analysis.listing_id == listing_id, Analysis.status == "pending")
    ).first()
    return row is not None


def has_analysis(session: Session, listing_id: str) -> bool:
    row = session.execute(select(Analysis.id).where(Analysis.listing_id == listing_id)).first()
    return row is not None


def profile_key_do_anuncio(session: Session, listing_id: str) -> str | None:
    """Profile of the first search that saw the listing.

    Never reclassified: changing the profile would change the variant key and
    therefore the group its price is compared against.
    """
    busca = (
        session.execute(
            select(Search)
            .join(ListingSearch, ListingSearch.search_id == Search.id)
            .where(ListingSearch.listing_id == listing_id)
            .order_by(ListingSearch.first_seen_at, ListingSearch.search_id)
            .limit(1)
        )
        .scalars()
        .first()
    )
    return busca.profile_key if busca is not None else None


def alguma_busca_dispensa_envio(session: Session, listing_id: str) -> bool:
    """True if any linked search (not just the first) accepts listings without shipping."""
    return (
        session.execute(
            select(Search.id)
            .join(ListingSearch, ListingSearch.search_id == Search.id)
            .where(ListingSearch.listing_id == listing_id, ~Search.exige_envio)
            .limit(1)
        )
        .scalars()
        .first()
        is not None
    )


def _corte_pelo_titulo(perfil, titulo: str | None) -> str:
    """Free title-based cut before detail and LLM; returns the verdict or "".

    Both cuts count as verdicts; only a new title reopens them.
    """
    if perfil.out_of_scope(titulo):
        return VEREDITO_FORA_DO_ESCOPO
    if sem_palavra_do_produto(perfil, titulo):
        return VEREDITO_SEM_PALAVRA
    return ""


def enfileirar_analise(session: Session, listing: Listing, trigger: str) -> Analysis | None:
    """Queue the listing for extraction, at most one pending analysis per listing.

    Out-of-scope listings are created as `skipped`, which mainly saves the
    detail request, the scarcest resource. The filter reads only the title:
    Wallapop's structured attributes are auto-filled and unreliable.
    """
    if has_pending_analysis(session, listing.id):
        return None
    # The shipping requirement is per search: cars never ship on Wallapop.
    if listing.shipping is not True and not alguma_busca_dispensa_envio(session, listing.id):
        return None
    profile_key = profile_key_do_anuncio(session, listing.id)
    veredito = _corte_pelo_titulo(get_profile(profile_key), listing.title)
    analysis = Analysis(
        listing_id=listing.id,
        trigger=trigger,
        price_at=listing.price,
        profile_key=profile_key,
        status="skipped" if veredito else "pending",
        verdict=veredito,
    )
    session.add(analysis)
    return analysis


def vale_o_detalhe(session: Session, listing: Listing, analysis: Analysis | None) -> bool:
    """Whether the listing is worth a request from the detail budget.

    Skips out-of-scope listings and symbolic prices below the profile floor
    ("1 EUR" meaning "message me").
    """
    profile_key = (
        analysis.profile_key
        if analysis is not None
        else profile_key_do_anuncio(session, listing.id)
    )
    perfil = get_profile(profile_key)
    if _corte_pelo_titulo(perfil, listing.title) or listing.price < perfil.ref_price_floor_eur:
        return False
    # Unknown shipping: the detail is what decides whether it can be queued.
    if listing.shipping is None:
        return True
    if analysis is None or analysis.status == "skipped":
        return False
    return True


def _garante_vinculo(
    session: Session, listing_id: str, search_id: int, *, baseline_origin: bool = False
) -> bool:
    """Ensure the (listing, search) link exists; True if it was just created."""
    vinculo = session.get(ListingSearch, (listing_id, search_id))
    if vinculo is None:
        session.add(
            ListingSearch(
                listing_id=listing_id,
                search_id=search_id,
                discovered_in_baseline=baseline_origin,
            )
        )
        return True
    vinculo.last_seen_at = utcnow()
    return False


def _tem_retrato(session: Session, listing_id: str) -> bool:
    """True if the listing was extracted at least once."""
    return (
        session.execute(
            select(Analysis.id).where(Analysis.listing_id == listing_id, Analysis.status == "done")
        ).first()
        is not None
    )


def _tem_veredito(session: Session, listing_id: str) -> bool:
    """True if the listing already has a decision that coming back online does not undo.

    A completed extraction, an LLM rejection and a title cut all count, so
    rejected listings are not re-analyzed on every revival. An analysis closed
    without the LLM because the listing went offline does not count.
    """
    return (
        session.execute(
            select(Analysis.id).where(Analysis.listing_id == listing_id, veredito_em_sql(Analysis))
        ).first()
        is not None
    )


def queda_de_preco(
    session: Session,
    cfg: Config,
    listing: Listing,
    prev_price: float | None,
    drop_threshold: float,
    works: list[PriceDropWork],
) -> int:
    """Handle a price drop the same way in full, incremental and detail paths.

    An extracted listing is rescored for free; one never extracted is queued
    for extraction only above the search's `price_drop_pct`. Work is collected
    in `works` for after the commit. Returns the drops queued in this session.
    """
    if not prev_price or listing.price >= prev_price:
        return 0
    work = prepare_price_drop(session, cfg, listing, prev_price)
    if work is not None:
        works.append(work)
        return 0
    drop_pct = 100 * (prev_price - listing.price) / prev_price
    # A lower price does not change a rejection.
    if (
        drop_pct >= drop_threshold
        and not _tem_veredito(session, listing.id)
        and enfileirar_analise(session, listing, "price_drop")
    ):
        return 1
    return 0


def _novo_anuncio(item: dict) -> Listing:
    return Listing(
        id=item["id"],
        title=item["title"],
        description=item["description"],
        price=item["price"],
        currency=item["currency"],
        shipping=item["shipping"],
        refurbished=item["refurbished"],
        reserved=item["reserved"],
        city=item["city"],
        seller_id=item["user_id"],
        web_url=(f"https://es.wallapop.com/item/{item['web_slug']}" if item["web_slug"] else ""),
        image_url=item["image_url"],
        attrs=json.dumps(_attrs_do_item(item)),
        posted_at=_posted_at(item["posted_at_ms"]),
        # Write-once; fields that change have their own columns.
        raw=json.dumps(item.get("raw"), ensure_ascii=False)
        if item.get("raw") is not None
        else None,
    )


@dataclass
class _Mudancas:
    """What a search result changed in a listing already stored."""

    preco_anterior: float | None = None
    titulo_mudou: bool = False
    ressuscitou: bool = False
    envio_anterior: bool | None = None


def _junta_attrs(listing: Listing, item: dict) -> None:
    """Merge, keeping detail-only attributes."""
    novos = _attrs_do_item(item)
    if not novos:
        return
    juntos = {**_attrs_gravados(listing), **novos}
    if juntos != _attrs_gravados(listing):
        listing.attrs = json.dumps(juntos, ensure_ascii=False)


def _atualiza_anuncio(
    session: Session, listing: Listing, item: dict, reavaliar: list[str] | None
) -> _Mudancas:
    mudancas = _Mudancas(envio_anterior=listing.shipping)
    if round(listing.price, 2) != round(item["price"], 2):
        mudancas.preco_anterior = listing.price
        listing.price = item["price"]
        session.add(PricePoint(listing_id=listing.id, price=item["price"]))
    mudancas.titulo_mudou = listing.title != item["title"]
    listing.title = item["title"]
    _junta_attrs(listing, item)
    reservado_antes = listing.reserved
    listing.reserved = item["reserved"]
    # Sellers can toggle shipping after publishing.
    listing.shipping = _envio(listing.shipping, item["shipping"])
    listing.last_seen_at = utcnow()
    if listing.status == "gone":
        listing.status = "active"
        mudancas.ressuscitou = True
    if reavaliar is not None and (
        (reservado_antes and not item["reserved"])
        or (mudancas.ressuscitou and _tem_retrato(session, listing.id))
    ):
        # The gate may have muted it for a state that changed (reserved,
        # gone); the caller re-evaluates after the page commit.
        reavaliar.append(listing.id)
    return mudancas


def _reabre_analise(session: Session, listing: Listing, mudancas: _Mudancas, trigger: str) -> None:
    """Queue a known listing again if what changed can alter the outcome."""
    if (
        mudancas.titulo_mudou
        and not _tem_retrato(session, listing.id)
        and _tem_veredito(session, listing.id)
    ):
        # The rejection was based on the old title ("Movil" may become
        # "iPhone 13 128GB"). The verdict marker keeps the queue from closing
        # this as a duplicate.
        reaberta = enfileirar_analise(session, listing, trigger)
        if reaberta is not None and reaberta.status == "pending":
            reaberta.verdict = VEREDITO_TITULO_NOVO
        return
    ligou_envio = mudancas.envio_anterior is not True and listing.shipping is True
    if (ligou_envio or mudancas.ressuscitou) and not _tem_veredito(session, listing.id):
        # Shipping turned on, or the listing came back from gone (sellers
        # often pause and reactivate). Its pending analysis was closed without
        # the LLM, so requeue unless a verdict already exists.
        enfileirar_analise(session, listing, trigger)


def upsert_listing(
    session: Session,
    search: Search,
    item: dict,
    *,
    enqueue_analysis: bool = True,
    analysis_trigger: str = "new",
    baseline_origin: bool = False,
    reavaliar: list[str] | None = None,
) -> tuple[Listing, bool, float | None, bool]:
    """Upsert the global listing and its link to this search.

    Returns (listing, created, previous_price, new_link). A listing already
    known from another search has created=False but new_link=True, which is
    what triggers the alert for this search.
    """
    listing = session.get(Listing, item["id"])
    criado = listing is None
    mudancas = _Mudancas()
    if criado:
        listing = _novo_anuncio(item)
        session.add(listing)
        session.add(PricePoint(listing_id=listing.id, price=item["price"]))
    else:
        mudancas = _atualiza_anuncio(session, listing, item, reavaliar)
    vinculo_novo = _garante_vinculo(session, listing.id, search.id, baseline_origin=baseline_origin)
    if enqueue_analysis and not criado:
        _reabre_analise(session, listing, mudancas, analysis_trigger)
    return listing, criado, mudancas.preco_anterior, vinculo_novo


def _registra_total_remoto(search: Search, token: str | None) -> None:
    """Store the total Wallapop reports for this search.

    Only valid on the first page of a fresh sweep: `remaining_documents` is
    relative to the cursor. A missing value keeps the old one.
    """
    total = cursor_api.remaining_documents(token)
    if total is not None:
        search.total_remoto = total


def apply_detail(listing: Listing, detail: dict) -> float | None:
    """Apply an item detail; return the previous price if it changed.

    The caller records the `PricePoint`, since it owns the session.
    """
    anterior: float | None = None
    preco = detail.get("price")
    if preco is not None and round(listing.price, 2) != round(float(preco), 2):
        anterior = listing.price
        listing.price = float(preco)
    if detail.get("description"):
        listing.description = detail["description"]
    veiculo = {k: v for k, v in _attrs_gravados(listing).items() if k in _ATTRS_DE_VEICULO}
    listing.attrs = json.dumps({**veiculo, **detail["attrs"]}, ensure_ascii=False)
    listing.shipping = _envio(listing.shipping, detail.get("shipping"))
    listing.condition = detail["attrs"].get("condition") or listing.condition
    listing.views = detail["views"]
    listing.favorites = detail["favorites"]
    # Keep the raw payload so it can be reprocessed without another request.
    if detail.get("raw") is not None:
        listing.detail_raw = json.dumps(detail["raw"], ensure_ascii=False)
    listing.detail_fetched = True
    listing.detail_fetched_at = utcnow()
    return anterior


def _aplica_detalhes(
    session: Session,
    cfg: Config,
    fetched: dict[str, dict],
    drop_threshold: float,
    works: list[PriceDropWork],
) -> int:
    """Apply fetched details; return how many price drops they revealed.

    The detail price can be newer than the one on the search page.
    """
    quedas = 0
    for listing_id, det in fetched.items():
        listing = session.get(Listing, listing_id)
        envio_anterior = listing.shipping
        anterior = apply_detail(listing, det)
        if (
            envio_anterior is not True
            and listing.shipping is True
            and not _tem_veredito(session, listing.id)
        ):
            enfileirar_analise(session, listing, "new")
        if anterior is not None:
            session.add(PricePoint(listing_id=listing.id, price=listing.price))
            quedas += queda_de_preco(session, cfg, listing, anterior, drop_threshold, works)
    return quedas


def _detalhe_vencido(listing: Listing, agora: datetime) -> bool:
    """True if this active listing's detail is older than REDETALHE_DIAS."""
    return (
        listing.status == "active"
        and not listing.discarded
        and listing.detail_fetched_at is not None
        and listing.detail_fetched_at < agora - timedelta(days=REDETALHE_DIAS)
    )


def _fetch_detail_safe(client, listing_id: str) -> dict | None:
    try:
        return client.item_detail(listing_id)
    except WallapopBlocked:
        raise
    except WallapopError:
        return None


def _busca_e_aplica_detalhes(
    sf, client, cfg: Config, ids: list[str], drop_threshold: float, heartbeat
) -> int:
    """Fetch details one at a time, each in its own transaction.

    The AI loop sees each detail as soon as it lands, and a block mid-batch
    keeps what was already stored. Returns the price drops revealed.
    """
    quedas = 0
    for listing_id in ids:
        det = _fetch_detail_safe(client, listing_id)
        _bate(heartbeat)
        if det is None:
            continue
        works: list[PriceDropWork] = []
        with sf() as s:
            quedas += _aplica_detalhes(s, cfg, {listing_id: det}, drop_threshold, works)
            s.commit()
        quedas += finish_price_drops(sf, cfg, works)
    return quedas


def run_baseline(sf, client, search_id: int, cfg: Config, heartbeat=None) -> SweepResult:
    """Silently sweep the existing catalog; mark it done only at the real end.

    Marking it done early would make the next full sweep treat old listings as
    new and flood alerts. A truncated baseline saves the cursor (the full-sweep
    field, unused until the baseline finishes) and resumes next cycle.
    """
    agora = utcnow()
    with sf() as s:
        search = s.get(Search, search_id)
        params = _params_da_busca(search, incremental=False)
        next_page, inicio, lidas_antes = _cursor_gravado(s, search, agora)
        s.commit()
    result = SweepResult()
    retomada = next_page is not None
    while result.pages < cfg.max_pages:
        items, next_page = client.search_page(params, next_page)
        result.pages += 1
        vinculos_para_notificar: list[str] = []
        with sf() as s:
            search = s.get(Search, search_id)
            if result.pages == 1 and not retomada:
                _registra_total_remoto(search, next_page)
            processa_acervo = not search.notify_enabled or search.notify_backlog
            trigger = "sensor_baseline" if not search.notify_enabled else "new"
            for it in items:
                listing, criado, _prev, vinculo_novo = upsert_listing(
                    s,
                    search,
                    it,
                    enqueue_analysis=processa_acervo,
                    analysis_trigger=trigger,
                    baseline_origin=True,
                )
                result.new += int(criado)
                if processa_acervo:
                    if has_analysis(s, listing.id):
                        if vinculo_novo:
                            # Already analyzed via another search: apply
                            # this search's threshold to that verdict.
                            vinculos_para_notificar.append(listing.id)
                    else:
                        enfileirar_analise(s, listing, trigger)
            # The end is a missing `next_page`, not an empty page: with
            # `distance_in_km` the API returns empty pages mid-sweep.
            if not next_page:
                result.completed = True
                search.baseline_done = True
                search.full_sweep_cursor = None
            else:
                _grava_cursor(search, next_page, inicio, lidas_antes + result.pages)
            s.commit()
        _notifica_vinculos_existentes(sf, search_id, vinculos_para_notificar)
        _bate(heartbeat)
        if result.completed:
            break
    return result


def _notifica_vinculos_existentes(sf, search_id: int, listing_ids: list[str]) -> None:
    """Queue alerts for new links; the persisted queue fills in the seller."""
    if not listing_ids:
        return
    for listing_id in dict.fromkeys(listing_ids):
        notificar_vinculo_novo(sf, listing_id, search_id)


@dataclass
class _Pendencias:
    """Work from one page that must run only after its commit."""

    works: list[PriceDropWork] = field(default_factory=list)
    vinculos: list[str] = field(default_factory=list)
    reavaliar: list[str] = field(default_factory=list)
    detalhes: list[str] = field(default_factory=list)


def _conclui_pagina(
    sf,
    client,
    search_id: int,
    cfg: Config,
    pendencias: _Pendencias,
    drop_threshold: float,
    heartbeat,
) -> int:
    """Run a committed page's pending work; return the price drops it queued."""
    quedas = finish_price_drops(sf, cfg, pendencias.works)
    # Links before details: a block during details raises and would otherwise
    # lose these alerts.
    _notifica_vinculos_existentes(sf, search_id, pendencias.vinculos)
    for listing_id in dict.fromkeys(pendencias.reavaliar):
        reavaliar_anuncio(sf, listing_id)
    quedas += _busca_e_aplica_detalhes(
        sf, client, cfg, pendencias.detalhes, drop_threshold, heartbeat
    )
    return quedas


def _enfileira_novo(session: Session, listing: Listing, detalhes: list[str], limite: int) -> None:
    """Queue a new listing and pick it for a detail request while under `limite`."""
    # Queue first so out-of-scope items skip the detail.
    analysis = enfileirar_analise(session, listing, "new")
    if len(detalhes) < limite and vale_o_detalhe(session, listing, analysis):
        detalhes.append(listing.id)


@dataclass
class _LeituraIncremental:
    """State carried across the pages of one incremental."""

    detalhes_restantes: int
    conhecidos_seguidos: int = 0
    novos: list[str] = field(default_factory=list)


def _processa_pagina_incremental(
    session: Session,
    cfg: Config,
    search: Search,
    items: list[dict],
    drop_threshold: float,
    leitura: _LeituraIncremental,
    pendencias: _Pendencias,
) -> tuple[bool, int]:
    """Upsert one page; return (reached known items, new links in this page)."""
    alcancou_conhecidos = False
    novos_na_pagina = 0
    for it in items:
        listing, criado, prev_price, vinculo_novo = upsert_listing(
            session, search, it, reavaliar=pendencias.reavaliar
        )
        if not criado:
            # Most drops (bump + price cut) are seen here first.
            queda_de_preco(session, cfg, listing, prev_price, drop_threshold, pendencias.works)
        if vinculo_novo:
            # New for this search, even if known from another one.
            leitura.conhecidos_seguidos = 0
            novos_na_pagina += 1
            leitura.novos.append(listing.id)
            if criado:
                _enfileira_novo(session, listing, pendencias.detalhes, leitura.detalhes_restantes)
            else:
                # Analyzed via another search: apply this one's min_score to
                # the existing verdict.
                pendencias.vinculos.append(listing.id)
        elif not it["bumped"]:
            leitura.conhecidos_seguidos += 1
            if leitura.conhecidos_seguidos >= _STOP_AFTER_KNOWN:
                alcancou_conhecidos = True
    return alcancou_conhecidos, novos_na_pagina


def _atualiza_horizontes(
    horizontes: list[dict],
    *,
    continuando: bool,
    next_page: str | None,
    alcancou_conhecidos: bool,
    novos_na_pagina: int,
) -> None:
    """Advance the drained horizon, or push one left behind by the top page."""
    if continuando:
        if next_page:
            horizontes[0]["token"] = next_page
        else:
            horizontes.pop(0)
        return
    # A top page kept open only by bumps adds no new horizon.
    if not alcancou_conhecidos and next_page and (not horizontes or novos_na_pagina > 0):
        horizontes.insert(0, {"token": next_page, "desde": utcnow().isoformat()})


def run_incremental(sf, client, search_id: int, cfg: Config, heartbeat=None) -> list[str]:
    """Read the top of the feed every round, then drain pending pages if budget allows.

    Behind the top is a stack of horizons (where a burst of new items was left
    unread, newest first). Each round with spare pages drains one page of the
    newest horizon; a new burst pushes onto the stack instead of replacing it.
    """
    agora = utcnow()
    with sf() as s:
        search = s.get(Search, search_id)
        params = _params_da_busca(search, incremental=True)
        drop_threshold = search.price_drop_pct
        horizontes = _horizontes_incrementais(search, agora)
    leitura = _LeituraIncremental(detalhes_restantes=cfg.detail_budget_per_cycle)
    pages = 0
    continuando = False
    while pages < cfg.max_pages:
        token_lido = horizontes[0]["token"] if continuando else None
        items, next_page = client.search_page(params, token_lido)
        pages += 1
        pendencias = _Pendencias()
        with sf() as s:
            search = s.get(Search, search_id)
            alcancou_conhecidos, novos_na_pagina = _processa_pagina_incremental(
                s, cfg, search, items, drop_threshold, leitura, pendencias
            )
            _atualiza_horizontes(
                horizontes,
                continuando=continuando,
                next_page=next_page,
                alcancou_conhecidos=alcancou_conhecidos,
                novos_na_pagina=novos_na_pagina,
            )
            if len(horizontes) > MAX_HORIZONTES_INCREMENTAIS:
                log.info(
                    "busca %s: %d horizontes pendentes, o mais velho sai (a completa do dia cobre)",
                    search_id,
                    len(horizontes),
                )
            _grava_horizontes_incrementais(search, horizontes)
            search.last_incremental_at = utcnow()
            s.commit()
        del horizontes[MAX_HORIZONTES_INCREMENTAIS:]
        leitura.detalhes_restantes -= len(pendencias.detalhes)
        _conclui_pagina(sf, client, search_id, cfg, pendencias, drop_threshold, heartbeat)
        _bate(heartbeat)
        if not horizontes:
            break
        continuando = True
    return leitura.novos


# Older horizons are dropped; the daily full sweep covers them.
MAX_HORIZONTES_INCREMENTAIS = 3


def _horizontes_incrementais(search: Search, agora: datetime) -> list[dict]:
    """Pending horizons, newest first. Tolerates garbage and the legacy format.

    Horizons older than VALIDADE_DO_CURSOR_H are dropped (tokens expire).
    """
    if not search.incremental_sweep_cursor:
        return []
    try:
        dados = json.loads(search.incremental_sweep_cursor)
        if "horizontes" in dados:
            brutos = dados["horizontes"]
        elif dados.get("token"):
            brutos = [{"token": dados["token"], "desde": agora.isoformat()}]
        else:
            return []
        limite = agora - timedelta(hours=VALIDADE_DO_CURSOR_H)
        horizontes = []
        for h in brutos:
            if h.get("token") and datetime.fromisoformat(h["desde"]) >= limite:
                horizontes.append({"token": h["token"], "desde": h["desde"]})
    except (ValueError, TypeError, KeyError, AttributeError):
        return []
    return horizontes[:MAX_HORIZONTES_INCREMENTAIS]


def _grava_horizontes_incrementais(search: Search, horizontes: list[dict]) -> None:
    if not horizontes:
        search.incremental_sweep_cursor = None
        return
    search.incremental_sweep_cursor = json.dumps(
        {"horizontes": horizontes[:MAX_HORIZONTES_INCREMENTAIS]}
    )


def _cursor_gravado(
    session: Session, search: Search, agora: datetime
) -> tuple[str | None, datetime, int]:
    """Read a half-done sweep: (token, start, pages read), or (None, now, 0).

    The stored start keeps coverage valid across parts: stamping the resume
    time would mark items seen in earlier parts as gone. Dropping an expired
    cursor notifies ops, because a search that never finishes within 24 h
    otherwise fails silently and never marks anything gone.
    """
    if not search.full_sweep_cursor:
        return None, agora, 0
    try:
        dados = json.loads(search.full_sweep_cursor)
        inicio = datetime.fromisoformat(dados["inicio"])
        token = dados.get("token")
    except (ValueError, TypeError, KeyError):
        log.warning("cursor de varredura ilegivel na busca %s, recomecando", search.id)
        return None, agora, 0
    if not token:
        return None, agora, 0
    if inicio < agora - timedelta(hours=VALIDADE_DO_CURSOR_H):
        paginas = int(dados.get("paginas") or 0)
        log.warning(
            "cursor da busca %s tem mais de %dh (%d paginas lidas), recomecando do topo",
            search.id,
            VALIDADE_DO_CURSOR_H,
            paginas,
        )
        with no_idioma_do_dono(session):
            notify_ops(
                session,
                _(
                    'A varredura completa de "%(nome)s" passou de %(horas)sh sem terminar '
                    "(%(paginas)s paginas lidas) e esta recomecando do topo. Enquanto isso "
                    "ela nao marca anuncio vendido. Convem aumentar o teto de paginas ou "
                    "estreitar a busca.",
                    nome=search.name,
                    horas=VALIDADE_DO_CURSOR_H,
                    paginas=paginas,
                ),
            )
        return None, agora, 0
    return token, inicio, int(dados.get("paginas") or 0)


def _grava_cursor(search: Search, token: str | None, inicio: datetime, paginas: int) -> None:
    search.full_sweep_cursor = json.dumps(
        {"token": token, "inicio": inicio.isoformat(), "paginas": paginas}
    )


@dataclass
class _LeituraCompleta:
    """State carried across the pages of one full sweep."""

    agora: datetime
    drop_threshold: float
    detalhes_restantes: int
    vistos: set[str] = field(default_factory=set)


def _processa_pagina_completa(
    session: Session,
    cfg: Config,
    search: Search,
    items: list[dict],
    leitura: _LeituraCompleta,
    pendencias: _Pendencias,
    result: SweepResult,
) -> None:
    rebuscar: list[str] = []
    for it in items:
        listing, criado, prev_price, vinculo_novo = upsert_listing(
            session, search, it, reavaliar=pendencias.reavaliar
        )
        leitura.vistos.add(listing.id)
        if criado:
            result.new += 1
            _enfileira_novo(session, listing, pendencias.detalhes, leitura.detalhes_restantes)
            continue
        if _detalhe_vencido(listing, leitura.agora):
            # New listings get the detail budget first.
            rebuscar.append(listing.id)
        if vinculo_novo:
            result.new += 1
            pendencias.vinculos.append(listing.id)
        result.drops += queda_de_preco(
            session, cfg, listing, prev_price, leitura.drop_threshold, pendencias.works
        )
    sobra = max(0, leitura.detalhes_restantes - len(pendencias.detalhes))
    pendencias.detalhes.extend(rebuscar[:sobra])


def _salva_progresso(
    sf, search_id: int, completed: bool, next_page: str | None, inicio: datetime, paginas: int
) -> None:
    """Save the cursor every page so an interrupted sweep resumes here."""
    with sf() as s:
        search = s.get(Search, search_id)
        if completed:
            search.full_sweep_cursor = None
        else:
            _grava_cursor(search, next_page, inicio, paginas)
        s.commit()


def _marca_sumidos(session: Session, search_id: int, vistos: set[str]) -> int:
    """Mark as gone the active listings no search covers anymore; return how many.

    A listing is covered while some active search has not finished a full sweep
    after last seeing it. A truncated sweep never stamps `last_full_sweep_at`,
    so it keeps the listing alive.
    """
    vinculo = aliased(ListingSearch)
    coberto = (
        exists()
        .where(
            vinculo.listing_id == Listing.id,
            Search.id == vinculo.search_id,
            Search.active.is_(True),
            Search.archived.is_(False),
            or_(
                Search.last_full_sweep_at.is_(None),
                Search.last_full_sweep_at <= vinculo.last_seen_at,
            ),
        )
        .correlate(Listing)
    )
    # A single JSON parameter: a long sweep sees more ids than SQLite takes as variables.
    ids_vistos = func.json_each(json.dumps(list(vistos))).table_valued("value")
    # One statement, so the write lock is not held across a query per listing.
    return session.execute(
        update(Listing)
        .where(
            Listing.status == "active",
            Listing.id.in_(
                select(ListingSearch.listing_id).where(ListingSearch.search_id == search_id)
            ),
            Listing.id.not_in(select(ids_vistos.c.value)),
            ~coberto,
        )
        .values(status="gone")
        .execution_options(synchronize_session="fetch")
    ).rowcount


def _fecha_varredura_completa(sf, search_id: int, inicio: datetime, vistos: set[str]) -> int:
    with sf() as s:
        search = s.get(Search, search_id)
        # Two stamps: coverage uses the start (for "gone"); scheduling uses
        # the end, so a sweep crossing midnight does not rerun the same day.
        search.last_full_sweep_at = inicio
        search.full_sweep_done_at = utcnow()
        sumidos = _marca_sumidos(s, search_id, vistos)
        s.commit()
    return sumidos


def run_full_sweep(sf, client, search_id: int, cfg: Config, heartbeat=None) -> SweepResult:
    agora = utcnow()
    with sf() as s:
        search = s.get(Search, search_id)
        params = _params_da_busca(search, incremental=False)
        leitura = _LeituraCompleta(
            agora=agora,
            drop_threshold=search.price_drop_pct,
            detalhes_restantes=cfg.detail_budget_per_cycle,
        )
        # The sweep is stamped with its start time (from the cursor on a
        # resume); links seen during it get a later `last_seen_at`.
        next_page, inicio, lidas_antes = _cursor_gravado(s, search, agora)
        s.commit()
    result = SweepResult()
    retomada = next_page is not None
    while result.pages < cfg.max_pages:
        items, next_page = client.search_page(params, next_page)
        result.pages += 1
        pendencias = _Pendencias()
        with sf() as s:
            search = s.get(Search, search_id)
            if result.pages == 1 and not retomada:
                _registra_total_remoto(search, next_page)
            _processa_pagina_completa(s, cfg, search, items, leitura, pendencias, result)
            s.commit()
        leitura.detalhes_restantes -= len(pendencias.detalhes)
        result.drops += _conclui_pagina(
            sf, client, search_id, cfg, pendencias, leitura.drop_threshold, heartbeat
        )
        # An empty page with `next_page` is not the end (see baseline).
        result.completed = not next_page
        _salva_progresso(
            sf, search_id, result.completed, next_page, inicio, lidas_antes + result.pages
        )
        _bate(heartbeat)
        if result.completed:
            break
    if result.completed:
        result.gone = _fecha_varredura_completa(sf, search_id, inicio, leitura.vistos)
    return result
