"""Rotas do dashboard. Todas sincronas (FastAPI roda em threadpool)."""
from __future__ import annotations

import json
import time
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
from app.telegram import defeitos_extraidos, send_test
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

# intervalo minimo entre dois testes de IA de verdade (o teste gasta cota)
IA_TEST_COOLDOWN_S = 60.0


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


def _pool_atual(request: Request, cfg=None):
    """O pool de IA em uso agora, resolvido na hora.

    O pool do startup congela a cadeia de modelos: depois que o painel troca
    uma chave, o worker recompoe o dele e quem guardou o antigo passa a mostrar
    modelos que ninguem mais chama. Por isso a ordem e worker primeiro.
    """
    worker = request.app.state.worker
    if worker is not None:
        return worker.pool
    if request.app.state.pool is not None:
        return request.app.state.pool
    from app.ai.providers import pool_efetivo

    return pool_efetivo(_sf(request), cfg or request.app.state.cfg)


def _client(request: Request):
    """O cliente da previa do cadastro, na MESMA fila do worker.

    Antes, a previa criava um cliente com o espacamento dele proprio e furava o
    do worker: os dois batiam no Wallapop ao mesmo tempo, cada um convencido de
    estar respeitando o intervalo.
    """
    factory = request.app.state.client_factory
    if factory is not None:
        return factory()
    return WallapopClient(request.app.state.cfg,
                          gate=request.app.state.gate)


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
                  interval_minutes: int = Form(5), price_drop_pct: int = Form(10),
                  sensor: bool = Form(False), notify_backlog: bool = Form(False)):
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
                     price_drop_pct=price_drop_pct,
                     notify_enabled=not sensor, notify_backlog=notify_backlog))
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
                  price_drop_pct: int = Form(...),
                  sensor: bool = Form(False), notify_backlog: bool = Form(False)):
    with _sf(request)() as s:
        search = s.get(Search, search_id)
        if search is None:
            return _redirect("/searches", "Busca nao encontrada.")
        search.name = name.strip()
        search.chat_id = chat_id.strip()
        search.min_score = min_score
        search.interval_minutes = interval_minutes
        search.price_drop_pct = price_drop_pct
        search.notify_enabled = not sensor
        search.notify_backlog = notify_backlog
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
                      "defects": defeitos_extraidos(a),
                      "red_flags": json.loads(a.risk_flags or "[]")}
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
    quotas = _pool_atual(request, cfg).quotas_today()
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


def _numero(bruto: str, conversor, rotulo: str,
            minimo: float | None = None, maximo: float | None = None) -> None:
    """Confere que o texto vira numero (e cabe na faixa), ou levanta ValueError.

    Sem isto, "abc" ia parar no banco: `config_efetiva` descartava com um
    warning que ninguem le, e a etiqueta do painel dizia "salvo aqui" sobre um
    valor que nao valia nada. No caso do centro era pior, porque latitude e
    texto: "abc" atravessava tudo e congelava nos `api_params` da busca.
    """
    try:
        valor = conversor(bruto)
    except (TypeError, ValueError):
        raise ValueError(f"{rotulo} precisa ser um numero ('{bruto}' nao e)")
    fora = ((minimo is not None and valor < minimo)
            or (maximo is not None and valor > maximo))
    if fora:
        raise ValueError(f"{rotulo} precisa estar entre {minimo} e {maximo}")


@router.post("/system/ia")
def save_ia(request: Request, gemini_api_key: str | None = Form(None),
            limpar_gemini_api_key: bool = Form(False),
            gemini_analyze_models: str | None = Form(None),
            gemini_confirm_models: str | None = Form(None),
            groq_api_key: str | None = Form(None),
            limpar_groq_api_key: bool = Form(False),
            groq_model: str | None = Form(None),
            groq_daily_budget: str | None = Form(None),
            groq_min_interval: str | None = Form(None),
            center_lat: str | None = Form(None),
            center_lon: str | None = Form(None)):
    from app.ai.providers import parse_chain
    from app.config_dinamica import valores_no_banco

    enviados = {
        "gemini_analyze_models": gemini_analyze_models,
        "gemini_confirm_models": gemini_confirm_models,
        "groq_model": groq_model,
        "groq_daily_budget": groq_daily_budget,
        "groq_min_interval": groq_min_interval,
        "center_lat": center_lat,
        "center_lon": center_lon,
    }
    # campo ausente no POST e "sem mudanca", nunca "apague": um formulario
    # parcial nao pode zerar o que o dono salvou noutra tela
    enviados = {campo: bruto.strip() for campo, bruto in enviados.items()
                if bruto is not None}
    try:
        for campo in ("gemini_analyze_models", "gemini_confirm_models"):
            if enviados.get(campo):
                parse_chain(enviados[campo])
        if enviados.get("groq_daily_budget"):
            _numero(enviados["groq_daily_budget"], int, "o orcamento diario do Groq",
                    minimo=1)
        if enviados.get("groq_min_interval"):
            _numero(enviados["groq_min_interval"], float,
                    "o intervalo minimo do Groq", minimo=0)
        if enviados.get("center_lat"):
            _numero(enviados["center_lat"], float, "a latitude do centro",
                    minimo=-90, maximo=90)
        if enviados.get("center_lon"):
            _numero(enviados["center_lon"], float, "a longitude do centro",
                    minimo=-180, maximo=180)
    except ValueError as exc:
        return _redirect("/system", f"Erro: {exc}")
    # segredo em branco nunca sobrescreve o que ja esta salvo (mesmo padrao do
    # token do Telegram); so o checkbox dedicado apaga de proposito
    if limpar_gemini_api_key:
        enviados["gemini_api_key"] = ""
    elif (gemini_api_key or "").strip():
        enviados["gemini_api_key"] = gemini_api_key.strip()
    if limpar_groq_api_key:
        enviados["groq_api_key"] = ""
    elif (groq_api_key or "").strip():
        enviados["groq_api_key"] = groq_api_key.strip()
    with _sf(request)() as s:
        efetiva = config_efetiva(s, request.app.state.cfg)
        guardados = valores_no_banco(s)
        valores = {}
        for campo, bruto in enviados.items():
            # gravar o valor que ja vale promoveria o campo a "salvo aqui" sem
            # ninguem ter mudado nada, e a etiqueta de procedencia passaria a
            # mentir sobre o formulario inteiro
            if bruto == str(getattr(efetiva, campo, "") or ""):
                continue
            if not bruto and campo not in guardados:
                continue  # nada salvo aqui: nao ha o que apagar
            valores[campo] = bruto
        if not valores:
            return _redirect("/system", "Nada mudou na configuracao de IA.")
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

    # Um clique gasta uma requisicao de CADA modelo da cadeia (o pool conta
    # antes de chamar e segue adiante quando o provedor recusa), e cada POST
    # monta um pool novo, sem o recuo em memoria que segura a mao. Sem esta
    # trava, vinte cliques com a chave errada zeravam a cota do dia.
    agora = time.monotonic()
    ultimo = getattr(request.app.state, "ia_test_last", 0.0) or 0.0
    if agora - ultimo < IA_TEST_COOLDOWN_S:
        faltam = int(IA_TEST_COOLDOWN_S - (agora - ultimo)) + 1
        return _redirect("/system", f"Espere {faltam}s para testar de novo "
                                    f"(cada teste gasta cota dos modelos).")
    pool_fn = request.app.state.ia_pool_fn or (
        lambda: pool_efetivo(_sf(request), request.app.state.cfg))
    pool = pool_fn()
    # cadeia de analise, nao a de confirmacao: os modelos dela tem 500 chamadas
    # por dia contra 20, entao o teste sai da parte barata do orcamento
    chain = pool.chain_analyze
    if not chain:
        return _redirect(
            "/system", "Configure a chave do Gemini ou a do Groq antes de testar.")
    request.app.state.ia_test_last = agora
    try:
        _dados, modelo = pool.complete_json(
            chain,
            "Responda apenas com um objeto JSON, nada mais.",
            'Responda com o JSON exato: {"ok": true}')
    except AllProvidersExhausted as exc:
        falhas = exc.falhas_de_provedor
        if falhas:
            # chave invalida cai aqui: o 401 rotaciona a cadeia igual a um 5xx
            # e chegava como "acabou a cota", que manda o dono esperar amanha
            # por um problema que ele resolve agora
            detalhe = ", ".join(f"{modelo} ({motivo})"
                                for modelo, motivo in falhas.items())
            return _redirect("/system", f"Teste falhou: o provedor recusou a "
                                        f"chamada, confira a chave. {detalhe}")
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
