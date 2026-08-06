"""Rotas do dashboard. Todas sincronas (FastAPI roda em threadpool)."""
from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from urllib.parse import quote

from fastapi import APIRouter, Form, Request
from fastapi.responses import RedirectResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy import func, select

from app.config_dinamica import config_efetiva, origens
from app.db import utcnow
from app.models import (
    Analysis,
    Listing,
    ListingSearch,
    Notification,
    PricePoint,
    Search,
)
from app.settings_store import get_setting, set_setting, set_settings
from app.telegram import send_test
from app.wallapop.client import WallapopClient, WallapopError
from app.wallapop.urlmap import params_for_sweep, search_url_to_params
from app.worker import run_backup

router = APIRouter()
templates = Jinja2Templates(directory=str(Path(__file__).parent / "templates"))

# rotulo em pt-BR para cada procedencia que `app.config_dinamica.origens` devolve
ROTULOS_ORIGEM = {
    "painel": "salvo aqui",
    "env": "vem do .env",
    "padrao": "padrao do codigo",
    None: "nao definido",
}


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
    with _sf(request)() as s:
        # o centro regional que vale (painel por cima do .env) entra nos
        # api_params gravados, entao toda varredura desta busca sai com ele
        cfg = config_efetiva(s, request.app.state.cfg)
    try:
        params = search_url_to_params(url, cfg=cfg)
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
        if search is None:
            return _redirect("/searches", "Busca nao encontrada.")
        search.active = not search.active
        s.commit()
        state = "retomada" if search.active else "pausada"
    return _redirect("/searches", f"Busca {state}.")


@router.post("/searches/{search_id}/rebaseline")
def rebaseline_search(request: Request, search_id: int):
    with _sf(request)() as s:
        search = s.get(Search, search_id)
        if search is None:
            return _redirect("/searches", "Busca nao encontrada.")
        search.baseline_done = False
        s.commit()
    return _redirect("/searches", "Baseline sera refeita no proximo ciclo.")


@router.post("/searches/{search_id}/archive")
def archive_search(request: Request, search_id: int):
    with _sf(request)() as s:
        search = s.get(Search, search_id)
        if search is None:
            return _redirect("/searches", "Busca nao encontrada.")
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
        if search is None:
            return _redirect("/searches", "Busca nao encontrada.")
        search.name = name.strip()
        search.chat_id = chat_id.strip()
        search.min_score = min_score
        search.interval_minutes = interval_minutes
        search.price_drop_pct = price_drop_pct
        s.commit()
    return _redirect("/searches", "Busca atualizada.")


def price_svg(points: list[tuple[datetime, float]],
              width: int = 600, height: int = 120) -> str:
    if len(points) < 2:
        return ""
    prices = [price for _dt, price in points]
    low, high = min(prices), max(prices)
    span = (high - low) or 1.0
    step = width / (len(points) - 1)
    coords = []
    for index, (_dt, price) in enumerate(points):
        x = index * step
        y = height - 10 - (price - low) / span * (height - 20)
        coords.append(f"{x:.0f},{y:.0f}")
    return (f'<svg class="chart" viewBox="0 0 {width} {height}" '
            f'width="100%" height="{height}">'
            f'<polyline points="{" ".join(coords)}"/></svg>')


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
    analyses_view = [{"a": a,
                      "defects": json.loads(a.defects or "[]"),
                      "red_flags": json.loads(a.red_flags or "[]")}
                     for a in analyses]
    return templates.TemplateResponse(
        request=request, name="listing.html",
        context={"msg": msg, "l": listing, "attrs": attrs, "searches": searches,
                 "analyses": analyses_view, "chart": chart})


@router.post("/listings/{listing_id}/discard")
def discard_listing(request: Request, listing_id: str):
    with _sf(request)() as s:
        listing = s.get(Listing, listing_id)
        if listing is None:
            return _redirect("/listings", "Anuncio nao encontrado.")
        listing.discarded = True
        s.commit()
    return _redirect(f"/listings/{listing_id}",
                     "Anuncio descartado, nao sera mais notificado.")


@router.get("/system")
def system_page(request: Request, msg: str = ""):
    with _sf(request)() as s:
        cfg = config_efetiva(s, request.app.state.cfg)
        origem_ia = {campo: ROTULOS_ORIGEM[valor]
                    for campo, valor in origens(s, request.app.state.cfg).items()}
        backlog = s.execute(select(func.count()).select_from(Analysis)
                            .where(Analysis.status == "pending")).scalar()
        failed = s.execute(select(func.count()).select_from(Analysis)
                           .where(Analysis.status == "failed")).scalar()
        ops = s.execute(select(Notification)
                        .where(Notification.reason == "ops")
                        .order_by(Notification.created_at.desc())
                        .limit(20)).scalars().all()
        token_set = bool(get_setting(s, "telegram_token"))
        error_chat = get_setting(s, "error_chat_id")
        gemini_key_set = bool(get_setting(s, "gemini_api_key"))
        groq_key_set = bool(get_setting(s, "groq_api_key"))
    pool = request.app.state.pool
    if pool is None:
        from app.ai.providers import pool_efetivo
        pool = pool_efetivo(_sf(request), cfg)
    quotas = pool.quotas_today()
    backups = sorted(Path(cfg.backup_dir).glob("wallapop-*.db"), reverse=True)
    return templates.TemplateResponse(
        request=request, name="system.html",
        context={"msg": msg, "backlog": backlog, "failed": failed, "ops": ops,
                 "quotas": quotas, "token_set": token_set,
                 "error_chat": error_chat, "backups": backups,
                 "cfg": cfg, "origem_ia": origem_ia,
                 "gemini_key_set": gemini_key_set, "groq_key_set": groq_key_set})


@router.post("/system/telegram")
def save_telegram(request: Request, telegram_token: str = Form(""),
                  error_chat_id: str = Form("")):
    with _sf(request)() as s:
        if telegram_token.strip():
            set_setting(s, "telegram_token", telegram_token.strip())
        set_setting(s, "error_chat_id", error_chat_id.strip())
        s.commit()
    return _redirect("/system", "Configuracao do Telegram salva.")


@router.post("/system/telegram/test")
def test_telegram(request: Request, chat_id: str = Form("")):
    with _sf(request)() as s:
        token = get_setting(s, "telegram_token")
        target = chat_id.strip() or get_setting(s, "error_chat_id")
    if not token or not target:
        return _redirect("/system", "Configure token e chat antes de testar.")
    send_fn = request.app.state.send_test_fn or send_test
    ok, detail = send_fn(token, target)
    prefix = "Teste OK" if ok else "Teste falhou"
    return _redirect("/system", f"{prefix}: {detail}")


@router.post("/system/ia")
def save_ia(request: Request, gemini_api_key: str = Form(""),
           limpar_gemini_api_key: bool = Form(False),
           gemini_analyze_models: str = Form(""),
           gemini_confirm_models: str = Form(""),
           groq_api_key: str = Form(""),
           limpar_groq_api_key: bool = Form(False),
           groq_model: str = Form(""),
           groq_daily_budget: str = Form(""),
           groq_min_interval: str = Form(""),
           center_lat: str = Form(""),
           center_lon: str = Form("")):
    from app.ai.providers import parse_chain

    analyze = gemini_analyze_models.strip()
    confirm = gemini_confirm_models.strip()
    try:
        if analyze:
            parse_chain(analyze)
        if confirm:
            parse_chain(confirm)
    except ValueError as exc:
        return _redirect("/system", f"Erro: {exc}")
    valores: dict[str, str] = {
        "gemini_analyze_models": analyze,
        "gemini_confirm_models": confirm,
        "groq_model": groq_model.strip(),
        "groq_daily_budget": groq_daily_budget.strip(),
        "groq_min_interval": groq_min_interval.strip(),
        "center_lat": center_lat.strip(),
        "center_lon": center_lon.strip(),
    }
    # segredo em branco nunca sobrescreve o que ja esta salvo (mesmo padrao do
    # token do Telegram); so o checkbox dedicado apaga de proposito
    if limpar_gemini_api_key:
        valores["gemini_api_key"] = ""
    elif gemini_api_key.strip():
        valores["gemini_api_key"] = gemini_api_key.strip()
    if limpar_groq_api_key:
        valores["groq_api_key"] = ""
    elif groq_api_key.strip():
        valores["groq_api_key"] = groq_api_key.strip()
    with _sf(request)() as s:
        set_settings(s, valores)
    return _redirect("/system", "Configuracao de IA salva.")


@router.post("/system/ia/test")
def test_ia(request: Request):
    """Faz uma chamada real de IA com as chaves vigentes e diz quem atendeu.

    Espelha o teste do Telegram pelo mesmo motivo: colar uma chave invalida e
    o erro mais provavel desta tela, e sem prova imediata ele so apareceria
    horas depois como silencio (nenhum anuncio analisado).
    """
    from app.ai.providers import AllProvidersExhausted, MalformedResponse, pool_efetivo

    pool_fn = request.app.state.ia_pool_fn or (
        lambda: pool_efetivo(_sf(request), request.app.state.cfg))
    pool = pool_fn()
    if not pool.chain_confirm:
        return _redirect(
            "/system", "Configure a chave do Gemini ou a do Groq antes de testar.")
    try:
        _dados, modelo = pool.complete_json(
            pool.chain_confirm,
            "Responda apenas com um objeto JSON, nada mais.",
            'Responda com o JSON exato: {"ok": true}')
    except AllProvidersExhausted:
        # as chaves estao de pe, o que acabou foi a cota do dia
        return _redirect(
            "/system",
            "Teste falhou: a cota de hoje acabou em todos os provedores configurados.")
    except MalformedResponse as exc:
        return _redirect("/system", f"Teste falhou: resposta invalida de {exc.model}.")
    return _redirect("/system", f"Teste OK: {modelo} respondeu.")


@router.post("/system/backup")
def manual_backup(request: Request):
    cfg = request.app.state.cfg
    dest = run_backup(cfg.db_path, cfg.backup_dir, cfg.backup_keep)
    return _redirect("/system", f"Backup criado: {dest.name}")
