"""Listings page: list, detail and discard."""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from urllib.parse import urlencode, urlparse

from fastapi import APIRouter, Request
from sqlalchemy import delete, exists, func, or_, select

from app.ai.portao import PISO_DO_TETO
from app.ai.vendedor import SUSPEITO
from app.api.comum import _redirect, _sf, templates
from app.db import utcnow
from app.i18n import N_, _
from app.models import (
    Analysis,
    Listing,
    ListingSearch,
    Notification,
    PricePoint,
    Search,
    Seller,
)
from app.telegram import defeitos_extraidos

router = APIRouter()


def price_svg(points: list[tuple[datetime, float]]) -> str:
    if len(points) < 2:
        return ""
    prices = [price for _dt, price in points]
    low, high = min(prices), max(prices)
    span = (high - low) or 1.0
    width, height = 600, 140
    margem_x, margem_y = 12, 22
    step = (width - 2 * margem_x) / (len(points) - 1)
    coords = []
    for index, (_dt, price) in enumerate(points):
        x = margem_x + index * step
        y = height - margem_y - (price - low) / span * (height - 2 * margem_y)
        coords.append((x, y, price))
    pontos = " ".join(f"{x:.0f},{y:.0f}" for x, y, _p in coords)
    # A dot per observation, with prices labelled on the first and last.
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


# Date filter periods in days; 0 means all. The first is the default.
PERIODOS = ((7, N_("7 dias")), (15, N_("15 dias")), (30, N_("30 dias")), (0, N_("todos")))
# Sort orders, the first being the default.
ORDENS = (
    ("recentes", N_("mais recentes")),
    ("preco", N_("menor preço")),
    ("nota", N_("maior nota")),
    ("desconto", N_("maior desconto")),
)
ORDEM_PADRAO = ORDENS[0][0]
POR_PAGINA = 50
_PAGINA_MAXIMA = 10_000


def _ultimo_valor(coluna: str, corr):
    """A column of the latest finished analysis of `corr` (correlated subquery)."""
    a = Analysis.__table__.alias()
    return (
        select(a.c[coluna])
        .where(a.c.listing_id == corr, a.c.status == "done")
        .order_by(a.c.id.desc())
        .limit(1)
        .scalar_subquery()
    )


def _ultima_nota(corr):
    return _ultimo_valor("score", corr)


def _ordem_de(ordem: str, c, nota, desconto) -> list:
    """ORDER BY terms over columns `c`; ties break on newest, then id."""
    desempate = [c.first_seen_at.desc(), c.id]
    if ordem == "preco":
        return [c.price.asc(), *desempate]
    if ordem == "nota":
        return [nota.desc().nulls_last(), *desempate]
    if ordem == "desconto":
        return [desconto.desc().nulls_last(), *desempate]
    return desempate


def _e_lixo():
    """Probable junk: junk text, a symbolic price for a search, or a suspect seller."""
    preco_simbolico = exists().where(
        ListingSearch.listing_id == Listing.id,
        Search.id == ListingSearch.search_id,
        Search.teto_eur.is_not(None),
        Listing.price < Search.teto_eur * PISO_DO_TETO,
    )
    vendedor_suspeito = exists().where(
        Seller.id == Listing.seller_id,
        or_(Seller.veredito == SUSPEITO, Seller.situacao == "sumiu"),
    )
    return or_(Listing.lixo.is_not(None), preco_simbolico, vendedor_suspeito)


def _filtrar(
    inner, *, search_id: int, status: str, min_score: int, q: str, dias: int, sem_lixo: bool
):
    """The listing filters shared by the page query and the hidden count."""
    if dias:
        inner = inner.where(Listing.first_seen_at >= utcnow() - timedelta(days=dias))
    if search_id:
        # EXISTS so a listing in several searches is not duplicated.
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
    if sem_lixo:
        inner = inner.where(~_e_lixo())
    return inner


def consulta_de_anuncios(
    *,
    search_id: int = 0,
    status: str = "",
    min_score: int = 0,
    q: str = "",
    dias: int = 7,
    sem_lixo: bool = False,
    pagina: int = 0,
    ordem: str = ORDEM_PADRAO,
):
    """Build the list query without running it (used by the query plan test).

    Selects columns only, since `raw` and `detail_raw` are ~8 KB per row. The
    recent and price orders read an index, so the LIMIT stops early and the
    score and price drop subqueries run only for the page's rows. The score and
    discount orders run their subquery for every listing before the LIMIT
    (~100 ms a page at 150k listings).
    """
    inner = _filtrar(
        select(
            Listing.id,
            Listing.title,
            Listing.price,
            Listing.image_url,
            Listing.reserved,
            Listing.discarded,
            Listing.city,
            Listing.status,
            Listing.first_seen_at,
        ),
        search_id=search_id,
        status=status,
        min_score=min_score,
        q=q,
        dias=dias,
        sem_lixo=sem_lixo,
    )
    pg = (
        inner.order_by(
            *_ordem_de(
                ordem,
                Listing,
                _ultima_nota(Listing.id),
                _ultimo_valor("discount_pct", Listing.id),
            )
        )
        .limit(POR_PAGINA + 1)
        .offset(pagina * POR_PAGINA)
        .subquery("pg")
    )
    pp = PricePoint.__table__.alias("pp")
    nota = _ultima_nota(pg.c.id)
    desconto = _ultimo_valor("discount_pct", pg.c.id)
    return select(
        pg,
        nota.label("score"),
        exists(select(1).where(pp.c.listing_id == pg.c.id).limit(1).offset(1)).label("queda"),
    ).order_by(*_ordem_de(ordem, pg.c, nota, desconto))


def pagina_de_anuncios(
    session,
    *,
    search_id: int = 0,
    status: str = "",
    min_score: int = 0,
    q: str = "",
    dias: int = 7,
    sem_lixo: bool = False,
    pagina: int = 0,
    ordem: str = ORDEM_PADRAO,
):
    """One page as `(rows, has_next)`; fetches one extra row instead of a COUNT."""
    linhas = session.execute(
        consulta_de_anuncios(
            search_id=search_id,
            status=status,
            min_score=min_score,
            q=q,
            dias=dias,
            sem_lixo=sem_lixo,
            pagina=pagina,
            ordem=ordem,
        )
    ).all()
    return linhas[:POR_PAGINA], len(linhas) > POR_PAGINA


def contar_ocultos(session, *, search_id=0, status="", min_score=0, q="", dias=7, **_) -> int:
    """Listings the other filters keep that the junk filter hides."""
    consulta = _filtrar(
        select(func.count()).select_from(Listing),
        search_id=search_id,
        status=status,
        min_score=min_score,
        q=q,
        dias=dias,
        sem_lixo=False,
    ).where(_e_lixo())
    return session.execute(consulta).scalar_one()


def _inteiro(valor, padrao: int, maximo: int | None = None) -> int:
    """Parse an int, falling back to the default when invalid or out of range."""
    try:
        n = int(str(valor).strip())
    except (TypeError, ValueError):
        return padrao
    if n < 0 or (maximo is not None and n > maximo):
        return padrao
    return n


def _url_da_lista(filtros: dict, **troca) -> str:
    """`/listings?...` with the current filters, overriding the given ones.

    Empty and zero values are omitted, except `dias`, where 0 means all.
    """
    dados = {**filtros, **troca}
    partes = {
        k: v
        for k, v in dados.items()
        if k != "dias" and v not in ("", 0, None) and not (k == "ordem" and v == ORDEM_PADRAO)
    }
    partes["dias"] = dados["dias"]
    return "/listings?" + urlencode(partes)


def _filtros_do_pedido(
    search_id: str,
    status: str,
    min_score: str,
    q: str,
    dias: str,
    sem_lixo: str = "",
    ordem: str = "",
) -> dict:
    """Query string values made safe, in the shape `pagina_de_anuncios` takes."""
    return {
        "search_id": _inteiro(search_id, 0),
        "status": status if status in ("active", "gone") else "",
        "min_score": _inteiro(min_score, 0, maximo=100),
        "q": q.strip()[:100],
        "dias": _inteiro(dias, 7) if dias.strip() in {"0", "7", "15", "30"} else 7,
        "sem_lixo": 1 if sem_lixo.strip() == "1" else 0,
        "ordem": ordem if ordem in dict(ORDENS) else ORDEM_PADRAO,
    }


@router.get("/listings")
def listings_page(
    request: Request,
    msg: str = "",
    search_id: str = "",
    status: str = "",
    min_score: str = "",
    q: str = "",
    dias: str = "",
    sem_lixo: str = "",
    pagina: str = "",
    ordem: str = "",
):
    filtros = _filtros_do_pedido(search_id, status, min_score, q, dias, sem_lixo, ordem)
    pagina = _inteiro(pagina, 0, maximo=_PAGINA_MAXIMA)
    with _sf(request)() as s:
        searches = s.execute(
            select(Search.id, Search.name)
            .where(Search.archived.is_(False))
            .order_by(Search.created_at)
        ).all()
        rows, tem_proxima = pagina_de_anuncios(
            s, **{**filtros, "sem_lixo": bool(filtros["sem_lixo"])}, pagina=pagina
        )
        ocultos = contar_ocultos(s, **filtros) if filtros["sem_lixo"] else 0
    return templates.TemplateResponse(
        request=request,
        name="listings.html",
        context={
            "msg": msg,
            "rows": rows,
            "searches": searches,
            "periodos": PERIODOS,
            "ordens": ORDENS,
            **filtros,
            "pagina": pagina,
            "tem_proxima": tem_proxima,
            "ocultos": ocultos,
            "filtrado": any(
                filtros[k] for k in ("search_id", "status", "min_score", "q", "sem_lixo")
            ),
            "url_anterior": (_url_da_lista(filtros, pagina=pagina - 1) if pagina else ""),
            "url_proxima": (_url_da_lista(filtros, pagina=pagina + 1) if tem_proxima else ""),
            "url_limpar": _url_da_lista(
                {
                    "search_id": 0,
                    "status": "",
                    "min_score": 0,
                    "q": "",
                    "sem_lixo": 0,
                    "ordem": filtros["ordem"],
                    "dias": filtros["dias"],
                }
            ),
        },
    )


def _volta_para(request: Request) -> str:
    """Back to the filtered list, only if the Referer is the panel itself."""
    ref = urlparse(request.headers.get("referer", ""))
    if ref.netloc == request.url.netloc and ref.path == "/listings":
        return "/listings" + (f"?{ref.query}" if ref.query else "")
    return "/listings"


@router.get("/listings/{listing_id}")
def listing_page(request: Request, listing_id: str, msg: str = ""):
    with _sf(request)() as s:
        listing = s.get(Listing, listing_id)
        if listing is None:
            return _redirect("/listings", _("Anuncio nao encontrado."))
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
    # The latest finished analysis is the current one; older ones are collapsed.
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
            return _redirect("/listings", _("Anuncio nao encontrado."))
        listing.discarded = True
        s.execute(
            delete(Notification).where(
                Notification.listing_id == listing_id,
                Notification.status.in_(("pending", "waiting_seller")),
            )
        )
        s.commit()
    msg = _("Anuncio descartado, nao sera mais notificado.")
    return _redirect(f"/listings/{listing_id}", msg)
