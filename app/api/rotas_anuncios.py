"""Tela de Anuncios: lista, detalhe e descarte."""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from urllib.parse import urlencode, urlparse

from fastapi import APIRouter, Request
from sqlalchemy import delete, exists, select

from app.api.comum import _redirect, _sf, templates
from app.db import utcnow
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


def price_svg(points: list[tuple[datetime, float]], width: int = 600, height: int = 140) -> str:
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
    bolinhas = "".join(
        f'<circle cx="{x:.0f}" cy="{y:.0f}" r="3.5" fill="currentColor"/>' for x, y, _p in coords
    )
    (x0, y0, p0), (x1, y1, p1) = coords[0], coords[-1]
    rotulos = (
        f'<text x="{x0:.0f}" y="{y0 - 8:.0f}" font-size="12">{p0:.0f}€</text>'
        f'<text x="{x1:.0f}" y="{y1 - 8:.0f}" font-size="12" '
        f'text-anchor="end">{p1:.0f}€</text>'
    )
    return (
        f'<svg class="chart" viewBox="0 0 {width} {height}" '
        f'width="100%" height="{height}">'
        f'<polyline points="{pontos}"/>{bolinhas}{rotulos}</svg>'
    )


# Periodos do filtro de data (dias); 0 = todos. O primeiro e o padrao.
PERIODOS = ((7, "7 dias"), (15, "15 dias"), (30, "30 dias"), (0, "todos"))
POR_PAGINA = 50
_PAGINA_MAXIMA = 10_000


def _ultima_nota(corr):
    """Nota da ultima analise CONCLUIDA do anuncio `corr` (subconsulta
    correlacionada; usa `ix_analyses_listing_status_id`)."""
    a = Analysis.__table__.alias()
    return (
        select(a.c.score)
        .where(a.c.listing_id == corr, a.c.status == "done")
        .order_by(a.c.id.desc())
        .limit(1)
        .scalar_subquery()
    )


def consulta_de_anuncios(
    *,
    search_id: int = 0,
    status: str = "",
    min_score: int = 0,
    q: str = "",
    dias: int = 7,
    pagina: int = 0,
):
    """A consulta da lista, sem executar (o teste de plano usa esta).

    So colunas (nunca a entidade: `raw` e `detail_raw` pesam ~8 KB por linha),
    e o LIMIT acontece ANTES das subconsultas de nota e de queda, que por isso
    rodam em no maximo 51 linhas.
    """
    inner = select(
        Listing.id,
        Listing.title,
        Listing.price,
        Listing.image_url,
        Listing.reserved,
        Listing.discarded,
        Listing.city,
        Listing.status,
        Listing.first_seen_at,
    )
    if dias:
        inner = inner.where(Listing.first_seen_at >= utcnow() - timedelta(days=dias))
    if search_id:
        # EXISTS pela PK de listing_searches: o anuncio pode estar em varias
        # buscas e a linha nao se duplica.
        inner = inner.where(
            exists().where(
                ListingSearch.listing_id == Listing.id, ListingSearch.search_id == search_id
            )
        )
    if status:
        inner = inner.where(Listing.status == status)
    if q:
        inner = inner.where(Listing.title.icontains(q, autoescape=True))
    if min_score:
        inner = inner.where(_ultima_nota(Listing.id) >= min_score)
    pg = (
        inner.order_by(Listing.first_seen_at.desc())
        .limit(POR_PAGINA + 1)
        .offset(pagina * POR_PAGINA)
        .subquery("pg")
    )
    pp = PricePoint.__table__.alias("pp")
    return select(
        pg,
        _ultima_nota(pg.c.id).label("score"),
        exists(select(1).where(pp.c.listing_id == pg.c.id).limit(1).offset(1)).label("queda"),
    ).order_by(pg.c.first_seen_at.desc())


def pagina_de_anuncios(
    session,
    *,
    search_id: int = 0,
    status: str = "",
    min_score: int = 0,
    q: str = "",
    dias: int = 7,
    pagina: int = 0,
):
    """Uma pagina da lista: `(linhas, tem_proxima)`. Sem COUNT: a 51a linha so
    diz se existe proxima pagina."""
    linhas = session.execute(
        consulta_de_anuncios(
            search_id=search_id, status=status, min_score=min_score, q=q, dias=dias, pagina=pagina
        )
    ).all()
    return linhas[:POR_PAGINA], len(linhas) > POR_PAGINA


def _inteiro(valor, padrao: int, minimo: int = 0, maximo: int | None = None) -> int:
    """Inteiro tolerante: lixo, negativo ou grande demais cai no padrao."""
    try:
        n = int(str(valor).strip())
    except (TypeError, ValueError):
        return padrao
    if n < minimo or (maximo is not None and n > maximo):
        return padrao
    return n


def _url_da_lista(filtros: dict, **troca) -> str:
    """`/listings?...` com os filtros atuais, trocando o que for passado.
    Vazio e zero ficam de fora (padrao), menos `dias`, que tem 0 = todos."""
    dados = {**filtros, **troca}
    partes = {k: v for k, v in dados.items() if k != "dias" and v not in ("", 0, None)}
    partes["dias"] = dados["dias"]
    return "/listings?" + urlencode(partes)


@router.get("/listings")
def listings_page(
    request: Request,
    msg: str = "",
    search_id: str = "",
    status: str = "",
    min_score: str = "",
    q: str = "",
    dias: str = "",
    pagina: str = "",
):
    search_id = _inteiro(search_id, 0)
    min_score = _inteiro(min_score, 0, maximo=100)
    status = status if status in ("active", "gone") else ""
    q = q.strip()[:100]
    dias = _inteiro(dias, 7) if dias.strip() in {"0", "7", "15", "30"} else 7
    pagina = _inteiro(pagina, 0, maximo=_PAGINA_MAXIMA)
    with _sf(request)() as s:
        searches = s.execute(
            select(Search.id, Search.name)
            .where(Search.archived.is_(False))
            .order_by(Search.created_at)
        ).all()
        rows, tem_proxima = pagina_de_anuncios(
            s,
            search_id=search_id,
            status=status,
            min_score=min_score,
            q=q,
            dias=dias,
            pagina=pagina,
        )
    filtros = {
        "search_id": search_id,
        "status": status,
        "min_score": min_score,
        "q": q,
        "dias": dias,
    }
    return templates.TemplateResponse(
        request=request,
        name="listings.html",
        context={
            "msg": msg,
            "rows": rows,
            "searches": searches,
            "periodos": PERIODOS,
            "dias": dias,
            "pagina": pagina,
            "search_id": search_id,
            "status": status,
            "min_score": min_score,
            "q": q,
            "tem_proxima": tem_proxima,
            "filtrado": bool(search_id or status or min_score or q),
            "url_anterior": (_url_da_lista(filtros, pagina=pagina - 1) if pagina else ""),
            "url_proxima": (_url_da_lista(filtros, pagina=pagina + 1) if tem_proxima else ""),
            "url_limpar": _url_da_lista(
                {"search_id": 0, "status": "", "min_score": 0, "q": "", "dias": dias}
            ),
        },
    )


def _volta_para(request: Request) -> str:
    """Volta para a lista com os filtros, so se o Referer for do proprio painel."""
    ref = urlparse(request.headers.get("referer", ""))
    if ref.netloc == request.url.netloc and ref.path == "/listings":
        return "/listings" + (f"?{ref.query}" if ref.query else "")
    return "/listings"


@router.get("/listings/{listing_id}")
def listing_page(request: Request, listing_id: str, msg: str = ""):
    with _sf(request)() as s:
        listing = s.get(Listing, listing_id)
        if listing is None:
            return _redirect("/listings", "Anuncio nao encontrado.")
        analyses = (
            s.execute(
                select(Analysis)
                .where(Analysis.listing_id == listing_id)
                .order_by(Analysis.created_at.desc(), Analysis.id.desc())
            )
            .scalars()
            .all()
        )
        points = s.execute(
            select(PricePoint.observed_at, PricePoint.price)
            .where(PricePoint.listing_id == listing_id)
            .order_by(PricePoint.observed_at, PricePoint.id)
        ).all()
        searches = (
            s.execute(
                select(Search.name)
                .join(ListingSearch, ListingSearch.search_id == Search.id)
                .where(ListingSearch.listing_id == listing_id)
                .order_by(Search.created_at, Search.id)
            )
            .scalars()
            .all()
        )
    chart = price_svg([(p.observed_at, p.price) for p in points])
    try:
        attrs = json.loads(listing.attrs or "{}")
    except ValueError:
        attrs = {}
    analyses_view = [{"a": a, "defects": defeitos_extraidos(a)} for a in analyses]
    # a nota que vale e a da ultima analise concluida; as outras ficam recolhidas
    atual = next((v for v in analyses_view if v["a"].status == "done"), None)
    anteriores = [v for v in analyses_view if v is not atual]
    return templates.TemplateResponse(
        request=request,
        name="listing.html",
        context={
            "msg": msg,
            "l": listing,
            "attrs": attrs,
            "searches": searches,
            "atual": atual,
            "anteriores": anteriores,
            "chart": chart,
            "n_precos": len(points),
            "voltar": _volta_para(request),
        },
    )


@router.post("/listings/{listing_id}/discard")
def discard_listing(request: Request, listing_id: str):
    with _sf(request)() as s:
        listing = s.get(Listing, listing_id)
        if listing is None:
            return _redirect("/listings", "Anuncio nao encontrado.")
        listing.discarded = True
        s.execute(
            delete(Notification).where(
                Notification.listing_id == listing_id, Notification.status == "pending"
            )
        )
        s.commit()
    return _redirect(f"/listings/{listing_id}", "Anuncio descartado, nao sera mais notificado.")
