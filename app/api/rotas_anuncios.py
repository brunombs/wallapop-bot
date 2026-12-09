"""Tela de Anuncios: lista, detalhe e descarte."""
from __future__ import annotations

import json
from datetime import datetime

from fastapi import APIRouter, Request
from sqlalchemy import delete, func, select

from app.api.comum import _redirect, _sf, templates
from app.models import (
    Analysis,
    Listing,
    ListingSearch,
    Notification,
    PricePoint,
    Search,
)
from app.telegram import defeitos_extraidos

router = APIRouter()


def price_svg(points: list[tuple[datetime, float]],
              width: int = 600, height: int = 140) -> str:
    if len(points) < 2:
        return ""
    prices = [price for _dt, price in points]
    low, high = min(prices), max(prices)
    span = (high - low) or 1.0
    margem_x, margem_y = 12, 22
    step = (width - 2 * margem_x) / (len(points) - 1)
    coords = []
    for index, (_dt, price) in enumerate(points):
        x = margem_x + index * step
        y = height - margem_y - (price - low) / span * (height - 2 * margem_y)
        coords.append((x, y, price))
    pontos = " ".join(f"{x:.0f},{y:.0f}" for x, y, _p in coords)
    # bolinha em cada observacao e o preco escrito na primeira e na ultima
    bolinhas = "".join(f'<circle cx="{x:.0f}" cy="{y:.0f}" r="3.5" fill="currentColor"/>'
                       for x, y, _p in coords)
    (x0, y0, p0), (x1, y1, p1) = coords[0], coords[-1]
    rotulos = (f'<text x="{x0:.0f}" y="{y0 - 8:.0f}" font-size="12">{p0:.0f}€</text>'
               f'<text x="{x1:.0f}" y="{y1 - 8:.0f}" font-size="12" '
               f'text-anchor="end">{p1:.0f}€</text>')
    return (f'<svg class="chart" viewBox="0 0 {width} {height}" '
            f'width="100%" height="{height}">'
            f'<polyline points="{pontos}"/>{bolinhas}{rotulos}</svg>')


@router.get("/listings")
def listings_page(request: Request, msg: str = "", search_id: int = 0,
                  status: str = "", min_score: int = 0, q: str = ""):
    with _sf(request)() as s:
        searches = s.execute(select(Search).where(Search.archived.is_(False))
                             .order_by(Search.created_at)).scalars().all()
        latest = (select(Analysis.listing_id,
                         func.max(Analysis.id).label("aid"))
                  .where(Analysis.status == "done")
                  .group_by(Analysis.listing_id).subquery())
        query = (select(Listing, Analysis)
                 .outerjoin(latest, latest.c.listing_id == Listing.id)
                 .outerjoin(Analysis, Analysis.id == latest.c.aid))
        if search_id:
            # O filtro passa pela associacao: o anuncio pode estar em varias
            # buscas, e o in_ evita duplicar a linha na listagem.
            query = query.where(Listing.id.in_(
                select(ListingSearch.listing_id)
                .where(ListingSearch.search_id == search_id)))
        if status:
            query = query.where(Listing.status == status)
        if q:
            query = query.where(Listing.title.ilike(f"%{q}%"))
        if min_score:
            query = query.where(Analysis.score >= min_score)
        rows = s.execute(query.order_by(Listing.first_seen_at.desc())
                         .limit(200)).all()
        dropped = set(s.execute(
            select(PricePoint.listing_id).group_by(PricePoint.listing_id)
            .having(func.count() > 1)).scalars())
    return templates.TemplateResponse(
        request=request, name="listings.html",
        context={"msg": msg, "rows": rows, "searches": searches,
                 "dropped": dropped, "search_id": search_id,
                 "status": status, "min_score": min_score, "q": q})


@router.get("/listings/{listing_id}")
def listing_page(request: Request, listing_id: str, msg: str = ""):
    with _sf(request)() as s:
        listing = s.get(Listing, listing_id)
        if listing is None:
            return _redirect("/listings", "Anuncio nao encontrado.")
        analyses = s.execute(
            select(Analysis).where(Analysis.listing_id == listing_id)
            .order_by(Analysis.created_at.desc())).scalars().all()
        points = s.execute(
            select(PricePoint).where(PricePoint.listing_id == listing_id)
            .order_by(PricePoint.observed_at, PricePoint.id)).scalars().all()
        searches = s.execute(
            select(Search)
            .join(ListingSearch, ListingSearch.search_id == Search.id)
            .where(ListingSearch.listing_id == listing_id)
            .order_by(Search.created_at, Search.id)).scalars().all()
    chart = price_svg([(p.observed_at, p.price) for p in points])
    attrs = json.loads(listing.attrs or "{}")
    analyses_view = [{"a": a, "defects": defeitos_extraidos(a)}
                     for a in analyses]
    return templates.TemplateResponse(
        request=request, name="listing.html",
        context={"msg": msg, "l": listing, "attrs": attrs, "searches": searches,
                 "analyses": analyses_view,
                 "chart": chart})


@router.post("/listings/{listing_id}/discard")
def discard_listing(request: Request, listing_id: str):
    with _sf(request)() as s:
        listing = s.get(Listing, listing_id)
        if listing is None:
            return _redirect("/listings", "Anuncio nao encontrado.")
        listing.discarded = True
        s.execute(delete(Notification).where(
            Notification.listing_id == listing_id,
            Notification.status == "pending"))
        s.commit()
    return _redirect(f"/listings/{listing_id}",
                     "Anuncio descartado, nao sera mais notificado.")
