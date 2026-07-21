"""Rotas do dashboard. Todas sincronas (FastAPI roda em threadpool)."""
from __future__ import annotations

import json
from pathlib import Path
from urllib.parse import quote

from fastapi import APIRouter, Form, Request
from fastapi.responses import RedirectResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy import select

from app.db import utcnow
from app.models import Search
from app.wallapop.client import WallapopClient, WallapopError
from app.wallapop.urlmap import params_for_sweep, search_url_to_params

router = APIRouter()
templates = Jinja2Templates(directory=str(Path(__file__).parent / "templates"))


def _sf(request: Request):
    return request.app.state.sf


def _redirect(url: str, msg: str) -> RedirectResponse:
    return RedirectResponse(f"{url}?msg={quote(msg)}", status_code=303)


@router.get("/health")
def health(request: Request):
    worker = request.app.state.worker
    stale = None
    if worker is not None and worker.last_loop_at is not None:
        stale = int((utcnow() - worker.last_loop_at).total_seconds())
    return {"ok": True,
            "worker_alive": bool(worker is not None and worker.is_alive()),
            "seconds_since_last_loop": stale}


@router.get("/")
def root():
    return RedirectResponse("/searches", status_code=303)


def _client(request: Request):
    factory = request.app.state.client_factory
    if factory is not None:
        return factory()
    return WallapopClient(request.app.state.cfg)


@router.get("/searches")
def searches_page(request: Request, msg: str = ""):
    with _sf(request)() as s:
        searches = s.execute(select(Search).where(Search.archived.is_(False))
                             .order_by(Search.created_at)).scalars().all()
    return templates.TemplateResponse(request=request, name="searches.html",
                                      context={"msg": msg, "searches": searches})


@router.post("/searches")
def create_search(request: Request, name: str = Form(...), url: str = Form(...),
                  chat_id: str = Form(...), min_score: int = Form(70),
                  interval_minutes: int = Form(5), price_drop_pct: int = Form(10)):
    try:
        params = search_url_to_params(url)
        items, _token = _client(request).search_page(
            params_for_sweep(params, incremental=True))
    except (ValueError, WallapopError) as exc:
        return _redirect("/searches", f"Erro: {exc}")
    with _sf(request)() as s:
        s.add(Search(name=name.strip(), url=url.strip(),
                     api_params=json.dumps(params, ensure_ascii=False),
                     chat_id=chat_id.strip(), min_score=min_score,
                     interval_minutes=interval_minutes,
                     price_drop_pct=price_drop_pct))
        s.commit()
    return _redirect("/searches",
                     f"Busca criada, {len(items)} anuncios na primeira pagina. "
                     f"Baseline comeca no proximo ciclo.")


@router.post("/searches/{search_id}/toggle")
def toggle_search(request: Request, search_id: int):
    with _sf(request)() as s:
        search = s.get(Search, search_id)
        search.active = not search.active
        s.commit()
        state = "retomada" if search.active else "pausada"
    return _redirect("/searches", f"Busca {state}.")


@router.post("/searches/{search_id}/rebaseline")
def rebaseline_search(request: Request, search_id: int):
    with _sf(request)() as s:
        s.get(Search, search_id).baseline_done = False
        s.commit()
    return _redirect("/searches", "Baseline sera refeita no proximo ciclo.")


@router.post("/searches/{search_id}/archive")
def archive_search(request: Request, search_id: int):
    with _sf(request)() as s:
        search = s.get(Search, search_id)
        search.archived = True
        search.active = False
        s.commit()
    return _redirect("/searches", "Busca arquivada.")


@router.post("/searches/{search_id}/update")
def update_search(request: Request, search_id: int, name: str = Form(...),
                  chat_id: str = Form(...), min_score: int = Form(...),
                  interval_minutes: int = Form(...),
                  price_drop_pct: int = Form(...)):
    with _sf(request)() as s:
        search = s.get(Search, search_id)
        search.name = name.strip()
        search.chat_id = chat_id.strip()
        search.min_score = min_score
        search.interval_minutes = interval_minutes
        search.price_drop_pct = price_drop_pct
        s.commit()
    return _redirect("/searches", "Busca atualizada.")
