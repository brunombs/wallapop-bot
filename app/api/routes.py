"""Rotas do dashboard. Todas sincronas (FastAPI roda em threadpool)."""
from __future__ import annotations

from pathlib import Path
from urllib.parse import quote

from fastapi import APIRouter, Request
from fastapi.responses import RedirectResponse
from fastapi.templating import Jinja2Templates

from app.db import utcnow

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


@router.get("/searches")
def searches_page(request: Request, msg: str = ""):
    # implementada de verdade na Task 15; por ora so renderiza a base
    return templates.TemplateResponse(request=request, name="base.html",
                                      context={"msg": msg})
