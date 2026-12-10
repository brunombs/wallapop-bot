"""Searches page, including their Telegram topics."""

from __future__ import annotations

import json
import logging
from datetime import UTC, timedelta

from fastapi import APIRouter, Form, HTTPException, Request
from fastapi.responses import RedirectResponse
from sqlalchemy import func, select, update

from app import busca_local, limites
from app.apagar_busca import apagar_busca, ids_da_familia
from app.api.comum import _redirect, _responder, _sf, quer_json, templates
from app.api.glossario import DICAS, ha
from app.config_dinamica import config_efetiva
from app.db import MADRID, devolver_paginas, utcnow
from app.models import Notification, Search
from app.preferencias import CONJUNTOS
from app.products import all_profiles, get_profile
from app.settings_store import get_setting, set_setting
from app.telegram import _topico_de_setting, resolve_route
from app.telegram_topicos import (
    INEXISTENTE,
    REABERTO,
    chat_e_forum,
    criar_topico,
    fechar_topico,
    reabrir_topico,
)
from app.wallapop.client import WallapopClient, WallapopError
from app.wallapop.urlmap import centro, params_for_sweep, search_url_to_params

router = APIRouter()
log = logging.getLogger(__name__)


@router.get("/")
def root():
    return RedirectResponse("/searches", status_code=303)


def _client(request: Request):
    """Client for the search preview, sharing the worker's request gate."""
    factory = request.app.state.client_factory
    if factory is not None:
        return factory()
    return WallapopClient(request.app.state.cfg, gate=request.app.state.gate)


def _profile_key_valida(key: str) -> bool:
    """Validate the profile key server side; the form value is untrusted."""
    return get_profile(key).key == key


def _teto_do_form(valor: str) -> int | None:
    """Blank means no price cap (None); 0 is a real cap.

    Unparseable input raises instead of silently becoming None.
    """
    v = (valor or "").strip().replace(",", ".")
    if not v:
        return None
    return max(int(float(v)), 0)


JANELA_ALERTAS = timedelta(days=7)


def alertas_7_dias(session) -> dict[int, int]:
    """Alerts actually sent in the last 7 days, per search id."""
    desde = utcnow() - JANELA_ALERTAS
    linhas = session.execute(
        select(Notification.search_id, func.count())
        .where(
            Notification.status == "sent",
            Notification.sent_at >= desde,
            Notification.search_id.is_not(None),
        )
        .group_by(Notification.search_id)
    ).all()
    return {busca: n for busca, n in linhas}


def _madri(quando):
    """Naive UTC datetime (as stored) converted to Madrid time."""
    return quando.replace(tzinfo=UTC).astimezone(MADRID)


def _data_de_madri(quando) -> str:
    return _madri(quando).strftime("%d/%m %H:%M")


def _hora_de_madri(quando, agora=None) -> str:
    """'15:30' for today, else '11/12 15:30', in Madrid time."""
    local = _madri(quando)
    hoje = _madri(agora or utcnow())
    return local.strftime("%H:%M" if local.date() == hoje.date() else "%d/%m %H:%M")


def _resumo_da_busca(search: Search) -> str:
    return (
        f"até {search.teto_eur} €" if search.teto_eur is not None else f"nota ≥ {search.min_score}"
    )


def dados_da_busca(session, search: Search, alertas: int = 0) -> dict:
    """JSON-ready data for a search row, used by the template and the JS.

    `estado` is one of pausada, bloqueada, baseline, sensor, ativa, in that
    order of priority.
    """
    agora = utcnow()
    dica = ""
    if not search.active:
        estado, ponto, texto = "pausada", "desconhecido", "pausada"
    elif limites.busca_bloqueada(search, agora):
        estado, ponto = "bloqueada", "atencao"
        texto = f"bloqueada até {_hora_de_madri(search.blocked_until, agora)}"
    elif not search.baseline_done:
        estado, ponto, texto, dica = ("baseline", "atencao", "baseline em andamento", "baseline")
    elif not search.notify_enabled:
        estado, ponto, texto, dica = "sensor", "sensor", "sensor", "sensor"
    else:
        estado, ponto, texto = "ativa", "ok", ""
    quando = search.last_incremental_at
    topico = search.telegram_topic_id
    return {
        "id": search.id,
        "nome": search.name,
        "estado": estado,
        "ponto": ponto,
        "texto": texto,
        "cls": {"atencao": "atencao", "sensor": "sensor"}.get(ponto, ""),
        "dica": DICAS[dica] if dica else "",
        "sr": "alertando" if estado == "ativa" else "",
        "resumo": _resumo_da_busca(search),
        "alertas": alertas,
        "alertas_texto": f"{alertas} {'alerta' if alertas == 1 else 'alertas'} · 7 dias",
        "quando": ha(quando),
        "quando_titulo": _data_de_madri(quando) if quando else "",
        "pausada": not search.active,
        "topico": "" if topico is None else str(topico),
        "fecha_topico": _topico_a_fechar(session, search) is not None,
    }


@router.get("/searches")
def searches_page(request: Request, msg: str = ""):
    with _sf(request)() as s:
        searches = (
            s.execute(select(Search).where(Search.archived.is_(False)).order_by(Search.created_at))
            .scalars()
            .all()
        )
        arquivadas = (
            s.execute(select(Search).where(Search.archived.is_(True)).order_by(Search.name))
            .scalars()
            .all()
        )
        alertas = alertas_7_dias(s)
        linhas = [{"s": x, "d": dados_da_busca(s, x, alertas.get(x.id, 0))} for x in searches]
    # Searches that already have a live local sibling get no "create local" button.
    com_local = {x.origem_id for x in searches if x.origem_id is not None}
    raios = {x.id: busca_local.raio_de(x.api_params) for x in searches if x.origem_id is not None}
    return templates.TemplateResponse(
        request=request,
        name="searches.html",
        context={
            "msg": msg,
            "linhas": linhas,
            "arquivadas": arquivadas,
            "perfis": all_profiles(),
            "com_local": com_local,
            "raios": raios,
            "raio_padrao": busca_local.RAIO_PADRAO_KM,
            "intervalo_local": busca_local.INTERVALO_PADRAO_MIN,
        },
    )


def _busca_json(request: Request, search_id: int) -> dict | None:
    """Fresh row data for a search, read after saving."""
    with _sf(request)() as s:
        search = s.get(Search, search_id)
        if search is None:
            return None
        return dados_da_busca(s, search, alertas_7_dias(s).get(search_id, 0))


def _abrir_topico_da_busca(sf, search_id: int) -> int | None:
    """Create the forum topic for this search, when possible.

    Only the network calls are guarded: on failure the search keeps posting
    to the group root. A database error while saving the topic still raises.
    The session is closed before calling Telegram so no lock is held during
    the network call.
    """
    with sf() as s:
        search = s.get(Search, search_id)
        # Not a truthiness check: None means "not chosen" (create a topic),
        # 0 means "group root" on purpose (leave it), N is an existing topic.
        if search is None or search.telegram_topic_id is not None:
            return None
        # Sensor searches never notify, so a topic would stay empty.
        if not search.notify_enabled:
            return None
        token = get_setting(s, "telegram_token")
        chat, _topico = resolve_route(s, search)
        nome = search.name
    if not (token and chat):
        return None
    try:
        if not chat_e_forum(token, chat):
            return None
        topico = criar_topico(token, chat, nome)
    except Exception:
        log.exception("Falha ao abrir o topico da busca %s", search_id)
        return None
    if not topico:
        return None
    with sf() as s:
        search = s.get(Search, search_id)
        # `is None` again: the root (0) may have been chosen meanwhile.
        if search is not None and search.telegram_topic_id is None:
            search.telegram_topic_id = topico
            s.commit()
    return topico


@router.post("/searches")
def create_search(
    request: Request,
    name: str = Form(...),
    url: str = Form(...),
    chat_id: str = Form(...),
    min_score: int = Form(70),
    interval_minutes: int = Form(5),
    price_drop_pct: int = Form(10),
    profile_key: str = Form(""),
    teto_eur: str = Form(""),
    margem_pct: int = Form(25),
    variantes_permitidas: str = Form(""),
    regras: str = Form(""),
    bloquear_vendedor_suspeito: bool = Form(False),
    sensor: bool = Form(False),
    notify_backlog: bool = Form(False),
    criar_local: bool = Form(False),
    raio_km: str = Form(str(busca_local.RAIO_PADRAO_KM)),
):
    # No default profile: a generic search would alert on any model under the cap.
    if not profile_key:
        return _redirect("/searches", "Escolha o tipo de produto. A busca nao foi criada.")
    if not _profile_key_valida(profile_key):
        return _redirect("/searches", f"Tipo de produto desconhecido: {profile_key}")
    if regras and regras not in CONJUNTOS:
        return _redirect("/searches", f"Conjunto de regras desconhecido: {regras}")
    if not 0 <= margem_pct <= 100:
        return _redirect("/searches", f"Margem invalida: {margem_pct} (use 0 a 100)")
    try:
        teto = _teto_do_form(teto_eur)
    except ValueError:
        return _redirect("/searches", f"Teto invalido: {teto_eur}")
    # Validate the local radius before saving anything.
    if criar_local and busca_local.raio_valido(raio_km) is None:
        return _redirect("/searches", f"Raio invalido: {raio_km} (km)")
    with _sf(request)() as s:
        # The effective regional center is stored in api_params.
        cfg = config_efetiva(s, request.app.state.cfg)
    try:
        params = search_url_to_params(url, cfg=cfg)
        items, _token = _client(request).search_page(params_for_sweep(params, incremental=True))
    except (ValueError, WallapopError) as exc:
        return _redirect("/searches", f"Erro: {exc}")
    with _sf(request)() as s:
        busca = Search(
            name=name.strip(),
            url=url.strip(),
            api_params=json.dumps(params, ensure_ascii=False),
            chat_id=chat_id.strip(),
            min_score=min(max(min_score, 0), 100),
            interval_minutes=min(max(interval_minutes, 1), 525_600),
            price_drop_pct=price_drop_pct,
            profile_key=profile_key,
            teto_eur=teto,
            margem_pct=margem_pct,
            variantes_permitidas=variantes_permitidas.strip(),
            regras=regras,
            bloquear_vendedor_suspeito=bloquear_vendedor_suspeito,
            notify_enabled=not sensor,
            notify_backlog=notify_backlog,
        )
        s.add(busca)
        s.commit()
        search_id = busca.id
    # Outside the session: no network calls inside an open transaction.
    _abrir_topico_da_busca(_sf(request), search_id)
    recado = (
        f"Busca criada, {len(items)} anuncios na primeira pagina. Baseline comeca no proximo ciclo."
    )
    if criar_local:
        # If the local search fails, the main one is kept and the message says so.
        ok, msg_local = _criar_local(
            request,
            search_id,
            f"{name.strip()} · Cáceres",
            raio_km,
            teto_eur,
            busca_local.INTERVALO_PADRAO_MIN,
        )
        recado += " " + msg_local if ok else f" A versao local nao foi criada: {msg_local}"
    return _redirect("/searches", recado)


@router.post("/searches/{search_id}/local")
def create_local_search(
    request: Request,
    search_id: int,
    name: str = Form(...),
    raio_km: str = Form(str(busca_local.RAIO_PADRAO_KM)),
    teto_eur: str = Form(""),
    interval_minutes: int = Form(busca_local.INTERVALO_PADRAO_MIN),
):
    """Create the local sibling of a search: same product, limited to a home radius.

    It is a snapshot; later edits to the origin do not propagate.
    """
    _ok, msg = _criar_local(request, search_id, name, raio_km, teto_eur, interval_minutes)
    return _redirect("/searches", msg)


def _criar_local(
    request: Request, search_id: int, name: str, raio_km: str, teto_eur: str, interval_minutes: int
) -> tuple[bool, str]:
    """Create the local sibling and return (ok, message); callers build the response."""
    raio = busca_local.raio_valido(raio_km)
    if raio is None:
        return False, f"Raio invalido: {raio_km} (km)"
    try:
        teto = _teto_do_form(teto_eur)
    except ValueError:
        return False, f"Teto invalido: {teto_eur}"
    with _sf(request)() as s:
        origem = s.get(Search, search_id)
        recusa = _recusa_da_local(s, origem)
        if recusa:
            return False, recusa
        lat, lon = centro(config_efetiva(s, request.app.state.cfg))
        try:
            params = busca_local.params_locais(json.loads(origem.api_params), raio, lat, lon)
        except (ValueError, TypeError, AttributeError):
            return False, "Os parametros da busca de origem estao ilegiveis."
    try:
        items, _token = _client(request).search_page(params_for_sweep(params, incremental=True))
    except (ValueError, WallapopError) as exc:
        return False, f"Erro: {exc}"
    with _sf(request)() as s:
        origem = s.get(Search, search_id)
        # Check again: a double click can pass the first guard.
        recusa = _recusa_da_local(s, origem)
        if recusa:
            return False, recusa
        local = Search(
            origem_id=origem.id,
            name=name.strip(),
            url=busca_local.url_com_raio(origem.url, raio),
            api_params=json.dumps(params, ensure_ascii=False),
            chat_id=origem.chat_id,
            min_score=origem.min_score,
            interval_minutes=min(max(interval_minutes, 1), 525_600),
            price_drop_pct=origem.price_drop_pct,
            profile_key=origem.profile_key,
            teto_eur=teto,
            margem_pct=origem.margem_pct,
            variantes_permitidas=origem.variantes_permitidas,
            regras=origem.regras,
            bloquear_vendedor_suspeito=origem.bloquear_vendedor_suspeito,
            # Few listings near home, so existing ones also alert.
            notify_enabled=True,
            notify_backlog=True,
        )
        s.add(local)
        s.commit()
        local_id = local.id
    _abrir_topico_da_busca(_sf(request), local_id)
    return True, (
        f"Busca local criada ({raio} km), {len(items)} anuncios "
        f"de hoje na previa. Baseline comeca no proximo ciclo."
    )


def _recusa_da_local(session, origem: Search | None) -> str | None:
    if origem is None or origem.archived:
        return "Busca nao encontrada."
    if origem.origem_id is not None:
        return "Esta busca ja e local."
    existente = (
        session.execute(
            select(Search.id).where(Search.origem_id == origem.id, Search.archived.is_(False))
        )
        .scalars()
        .first()
    )
    if existente is not None:
        return "Esta busca ja tem uma versao local."
    return None


@router.post("/searches/{search_id}/topico")
def criar_topico_da_busca(request: Request, search_id: int):
    sf = _sf(request)
    # Read only to pick the message for sensors; the real guard is in
    # `_abrir_topico_da_busca`.
    with sf() as s:
        search = s.get(Search, search_id)
        if search is not None and not search.notify_enabled:
            return _redirect("/searches", "Busca sensor nunca notifica, entao nao ganha topico.")
    topico = _abrir_topico_da_busca(sf, search_id)
    if topico:
        return _redirect("/searches", f"Topico {topico} criado no forum.")
    return _redirect(
        "/searches",
        "Nao deu para criar o topico: confira se o chat e um "
        "forum, se o token esta salvo e se o bot e administrador "
        "com o direito de gerenciar topicos.",
    )


@router.post("/searches/{search_id}/toggle")
def toggle_search(request: Request, search_id: int):
    with _sf(request)() as s:
        search = s.get(Search, search_id)
        if search is None:
            return _responder(request, "/searches", "Busca nao encontrada.", ok=False, status=404)
        search.active = not search.active
        s.commit()
        state = "retomada" if search.active else "pausada"
    return _responder(
        request,
        "/searches",
        f"Busca {state}.",
        busca=_busca_json(request, search_id) if quer_json(request) else None,
    )


@router.post("/searches/{search_id}/rebaseline")
def rebaseline_search(request: Request, search_id: int):
    with _sf(request)() as s:
        search = s.get(Search, search_id)
        if search is None:
            return _redirect("/searches", "Busca nao encontrada.")
        search.baseline_done = False
        s.commit()
    return _redirect("/searches", "Baseline sera refeita no proximo ciclo.")


def _topico_a_fechar(session, search: Search) -> tuple[str, int] | None:
    """The (chat, topic) that archiving this search may close, or None.

    Must run before archiving. Never closes the global topic, the ops topics,
    or a topic shared with another live search. Topics are compared as
    (chat, topic) pairs because thread ids are only unique per group.
    """
    # Fast path only; the check below is what actually guards it.
    if not search.telegram_topic_id:
        return None
    chat, topico = resolve_route(session, search)
    if not (chat and topico):
        return None
    reservados = [
        (
            get_setting(session, "telegram_chat_id"),
            _topico_de_setting(session, "telegram_topic_id"),
        ),
        (get_setting(session, "error_chat_id"), _topico_de_setting(session, "error_topic_id")),
        (get_setting(session, "error_chat_id"), _topico_de_setting(session, "rotina_topic_id")),
    ]
    if any(str(chat) == str(c) and topico == t for c, t in reservados if t):
        return None
    outras = (
        session.execute(
            select(Search).where(
                Search.id != search.id,
                Search.archived.is_(False),
                Search.telegram_topic_id == topico,
            )
        )
        .scalars()
        .all()
    )
    for outra in outras:
        chat_da_outra, _ = resolve_route(session, outra)
        if str(chat_da_outra) == str(chat):
            return None
    return str(chat), int(topico)


BUSCA_ARQUIVADA_ERRO = "busca arquivada"


@router.post("/searches/{search_id}/archive")
def archive_search(request: Request, search_id: int, topico: str = Form("arquivar")):
    """Archive the search and handle its topic.

    `topico` is "manter", "arquivar" (default) or "apagar". "apagar" only
    changes how the topic is closed; `_topico_a_fechar` still decides whether.
    """
    with _sf(request)() as s:
        search = s.get(Search, search_id)
        if search is None:
            return _redirect("/searches", "Busca nao encontrada.")
        alvo = _topico_a_fechar(s, search) if topico != "manter" else None
        token = get_setting(s, "telegram_token")
        search.archived = True
        search.active = False
        # Drop pending alerts, or they would fail against the closed topic.
        canceladas = s.execute(
            update(Notification)
            .where(Notification.search_id == search_id, Notification.status == "pending")
            .values(status="failed", error=BUSCA_ARQUIVADA_ERRO)
        ).rowcount
        s.commit()
    # After commit: no network calls inside an open transaction.
    encerrado = False
    if alvo and token:
        try:
            encerrado = fechar_topico(token, alvo[0], alvo[1], apagar=(topico == "apagar"))
        except Exception:
            log.exception("Falha ao encerrar o topico %s", alvo)
    recado = f"Busca arquivada ({canceladas} alertas pendentes cancelados)."
    if encerrado:
        recado += " Topico " + ("apagado." if topico == "apagar" else "arquivado no forum.")
    elif alvo:
        recado += " O topico nao pode ser encerrado (veja o log)."
    return _redirect("/searches", recado)


@router.post("/searches/{search_id}/restaurar")
def restaurar_search(request: Request, search_id: int):
    """Restore an archived search as paused and try to reopen its topic.

    If Telegram says the topic no longer exists, the id is cleared so a new
    one is created when the search resumes.
    """
    topico = chat = token = None
    with _sf(request)() as s:
        search = s.get(Search, search_id)
        if search is None or not search.archived:
            return _redirect("/searches", "Busca arquivada nao encontrada.")
        # A family alerts each listing once, which assumes one live origin and
        # at most one live local search.
        if search.origem_id is not None:
            origem = s.get(Search, search.origem_id)
            if origem is None or origem.archived:
                return _redirect(
                    "/searches",
                    f'Nao deu para restaurar "{search.name}": a busca de '
                    "origem esta arquivada. Restaure a origem primeiro.",
                )
            outra = (
                s.execute(
                    select(Search.id).where(
                        Search.origem_id == search.origem_id,
                        Search.archived.is_(False),
                        Search.id != search.id,
                    )
                )
                .scalars()
                .first()
            )
            if outra is not None:
                return _redirect(
                    "/searches",
                    f'Nao deu para restaurar "{search.name}": a origem ja tem outra versao local.',
                )
        search.archived = False
        search.active = False
        nome = search.name
        if search.telegram_topic_id:
            topico = search.telegram_topic_id
            token = get_setting(s, "telegram_token")
            chat, _ = resolve_route(s, search)
        s.commit()
    recado = f'Busca "{nome}" restaurada, pausada.'
    if topico and token and chat:
        # After commit: no network calls inside an open transaction.
        try:
            resultado = reabrir_topico(token, str(chat), int(topico))
        except Exception:
            log.exception("Falha ao reabrir o topico %s", topico)
            resultado = None
        if resultado == REABERTO:
            recado += " Topico reaberto."
        elif resultado == INEXISTENTE:
            with _sf(request)() as s:
                busca = s.get(Search, search_id)
                # Only clear it if the topic was not changed meanwhile.
                if busca is not None and busca.telegram_topic_id == topico:
                    busca.telegram_topic_id = None
                    s.commit()
            # Recreate only because the topic was just confirmed missing.
            try:
                novo = _abrir_topico_da_busca(_sf(request), search_id)
            except Exception:
                log.exception("Falha ao recriar o topico da busca %s", search_id)
                novo = None
            recado += (
                " O topico tinha sido apagado no Telegram; um novo foi criado."
                if novo
                else " O topico tinha sido apagado no Telegram; crie um "
                "novo em Avancado > Criar topico."
            )
        else:
            recado += (
                " Nao deu para reabrir o topico no Telegram (veja o "
                "log); a busca voltou assim mesmo."
            )
    return _redirect("/searches", recado)


@router.post("/searches/{search_id}/apagar")
def apagar_search(request: Request, search_id: int, topico: str = Form("apagar")):
    """Permanently delete the search and the data only it uses.

    The topic follows the `_topico_a_fechar` guards and defaults to "apagar".
    """
    with _sf(request)() as s:
        if s.get(Search, search_id) is None:
            return _redirect("/searches", "Busca nao encontrada.")
        familia = ids_da_familia(s, search_id)
        # Archive the family first so a sibling in the same topic does not
        # count as another live search.
        buscas = [s.get(Search, i) for i in familia]
        for b in buscas:
            b.archived = True
            b.active = False
        s.flush()
        alvos = set()
        if topico != "manter":
            for b in buscas:
                alvo = _topico_a_fechar(s, b)
                if alvo:
                    alvos.add(alvo)
        token = get_setting(s, "telegram_token")
        nome = buscas[0].name
        r = apagar_busca(s, search_id)
        devolver_paginas(s)
    # After commit: no network calls inside an open transaction.
    encerrados = 0
    for chat, top in sorted(alvos):
        if not token:
            break
        try:
            encerrados += bool(fechar_topico(token, chat, top, apagar=(topico == "apagar")))
        except Exception:
            log.exception("Falha ao encerrar o topico %s", (chat, top))
    recado = (
        f'Busca "{nome}" apagada'
        + (f" (com {r.buscas - 1} versao local)" if r.buscas > 1 else "")
        + f": {r.anuncios} anuncios, {r.analises} analises, "
        f"{r.avisos} avisos e {r.vendedores} vendedores removidos."
    )
    if encerrados:
        recado += " Topico " + ("apagado." if topico == "apagar" else "arquivado no forum.")
    elif alvos:
        recado += " O topico nao pode ser encerrado (veja o log)."
    return _redirect("/searches", recado)


def _topico_do_formulario(bruto: str) -> int | None:
    """Map the topic field to the column states.

    "" or invalid -> None (inherit, allows auto-creation); "0" -> 0 (group
    root); "N" -> N. Avoid `or None` here: it would turn 0 into None.
    """
    bruto = (bruto or "").strip()
    if not bruto:
        return None
    try:
        valor = int(bruto)
    except ValueError:
        return None
    # Thread ids are always positive.
    return valor if valor >= 0 else None


@router.post("/searches/{search_id}/update")
def update_search(
    request: Request,
    search_id: int,
    name: str = Form(...),
    chat_id: str = Form(...),
    min_score: int = Form(...),
    interval_minutes: int = Form(...),
    price_drop_pct: int = Form(...),
    profile_key: str = Form("generico"),
    teto_eur: str | None = Form(None),
    margem_pct: int | None = Form(None),
    variantes_permitidas: str | None = Form(None),
    regras: str | None = Form(None),
    bloquear_vendedor_suspeito: bool = Form(False),
    sensor: bool = Form(False),
    notify_backlog: bool = Form(False),
    telegram_topic_id: str = Form(""),
    raio_km: str | None = Form(None),
):
    def recusa(msg: str, status: int | None = None):
        return _responder(request, "/searches", msg, ok=False, status=status)

    # The JS shows what was typed, so in JSON mode out-of-range values are
    # rejected instead of silently clamped.
    if quer_json(request):
        erro = _erro_estrito(
            name, min_score, interval_minutes, price_drop_pct, teto_eur, margem_pct
        )
        if erro:
            return recusa(erro)
    if not _profile_key_valida(profile_key):
        return recusa(f"Tipo de produto desconhecido: {profile_key}")
    if regras and regras not in CONJUNTOS:
        return recusa(f"Conjunto de regras desconhecido: {regras}")
    if margem_pct is not None and not 0 <= margem_pct <= 100:
        return recusa(f"Margem invalida: {margem_pct} (use 0 a 100)")
    try:
        teto = _teto_do_form(teto_eur) if teto_eur is not None else None
    except ValueError:
        return recusa(f"Teto invalido: {teto_eur}")
    raio = None
    if raio_km is not None:
        raio = busca_local.raio_valido(raio_km)
        if raio is None:
            return recusa(f"Raio invalido: {raio_km} (km)")
    with _sf(request)() as s:
        search = s.get(Search, search_id)
        if search is None:
            return recusa("Busca nao encontrada.", status=404)
        if (
            raio is not None
            and search.origem_id is not None
            and busca_local.raio_de(search.api_params)
        ):
            _muda_o_raio(search, raio)
        era_sensor = not search.notify_enabled
        # Old chat, read before overwriting; see `trocou_de_chat` below.
        chat_antigo = search.chat_id or ""
        search.name = name.strip()
        search.chat_id = chat_id.strip()
        trocou_de_chat = search.chat_id != chat_antigo
        search.min_score = min(max(min_score, 0), 100)
        search.interval_minutes = min(max(interval_minutes, 1), 525_600)
        search.price_drop_pct = price_drop_pct
        # A missing field means "no change"; a present empty one means "no cap".
        if teto_eur is not None:
            search.teto_eur = teto
        if margem_pct is not None:
            search.margem_pct = margem_pct
        if variantes_permitidas is not None:
            search.variantes_permitidas = variantes_permitidas.strip()
        if regras is not None:
            search.regras = regras
        # Plain checkbox: the form always sends it, so missing means unchecked.
        search.bloquear_vendedor_suspeito = bloquear_vendedor_suspeito
        # Applies to new listings only; existing ones keep the profile of the
        # first search that saw them.
        search.profile_key = profile_key
        search.notify_enabled = not sensor
        virou_alerta = era_sensor and search.notify_enabled
        search.notify_backlog = notify_backlog
        # Thread ids are only valid in their own group, and the form prefills
        # the old topic. On a chat change, reset it to None so the search
        # inherits the new chat's topic instead of a foreign id.
        if trocou_de_chat:
            search.telegram_topic_id = None
        else:
            search.telegram_topic_id = _topico_do_formulario(telegram_topic_id)
        s.commit()
    # A sensor that starts alerting gets its topic now, outside the transaction.
    if virou_alerta:
        _abrir_topico_da_busca(_sf(request), search_id)
    recado = "Busca atualizada."
    if trocou_de_chat:
        recado += " Chat trocado: o topico anterior nao vale no chat novo e foi limpo."
    return _responder(
        request,
        "/searches",
        recado,
        busca=_busca_json(request, search_id) if quer_json(request) else None,
    )


def _erro_estrito(
    name: str,
    min_score: int,
    interval_minutes: int,
    price_drop_pct: int,
    teto_eur: str | None,
    margem_pct: int | None,
) -> str | None:
    """The first out-of-range field as a short message (JSON mode only)."""
    if not name.strip():
        return "o nome não pode ficar vazio"
    if teto_eur is not None:
        try:
            if (_teto_bruto(teto_eur) or 0) < 0:
                return "o teto não pode ser negativo"
        except ValueError:
            pass  # unparseable values are reported elsewhere
    if not 0 <= min_score <= 100:
        return "a nota vai de 0 a 100"
    if margem_pct is not None and not 0 <= margem_pct <= 100:
        return "a margem vai de 0 a 100"
    if interval_minutes < 1:
        return "o intervalo mínimo é 1 minuto"
    if interval_minutes > 525_600:
        return "o intervalo máximo é 525600 minutos (1 ano)"
    if price_drop_pct < 1:
        return "a queda mínima é 1%"
    return None


def _teto_bruto(valor: str) -> int | None:
    """Like `_teto_do_form`, without clamping at zero."""
    v = (valor or "").strip().replace(",", ".")
    return int(float(v)) if v else None


def _muda_o_raio(search: Search, raio: int) -> None:
    if busca_local.raio_de(search.api_params) == str(raio):
        return
    params = json.loads(search.api_params)
    params["distance_in_km"] = str(raio)
    search.api_params = json.dumps(params, ensure_ascii=False)
    search.url = busca_local.url_com_raio(search.url, raio)
    # Stored pagination cursors belong to the old radius.
    search.full_sweep_cursor = None
    search.incremental_sweep_cursor = None


@router.post("/system/notifications/{notification_id}/resolve")
def resolve_uncertain_notification(request: Request, notification_id: int, action: str = Form(...)):
    if action not in {"mark_sent", "retry"}:
        raise HTTPException(status_code=400, detail="acao invalida")
    with _sf(request)() as s:
        row = s.get(Notification, notification_id)
        if row is None or row.status != "delivery_unknown":
            raise HTTPException(status_code=409, detail="envio nao esta incerto")
        row.status = "sent" if action == "mark_sent" else "pending"
        row.error = f"resolvido manualmente: {action}"
        if action == "mark_sent":
            row.sent_at = row.sent_at or utcnow()
        transition = (row.id, row.status, row.seller_error_kind, row.telegram_message_id)
        s.commit()
    log.info(
        "notification transition notification_id=%s status=%s "
        "seller_result=%s telegram_message_id=%s",
        *transition,
    )
    return _redirect("/system", "Envio incerto atualizado.")


@router.post("/system/telegram/topico")
def criar_topico_de_ops(request: Request, qual: str = Form(...)):
    """Create the alarms or routine topic in the ops chat.

    `qual` is "error_topic_id" or "rotina_topic_id".
    """
    nomes = {"error_topic_id": "Alarmes", "rotina_topic_id": "Rotina"}
    if qual not in nomes:
        return _redirect("/system", "Topico desconhecido.")
    with _sf(request)() as s:
        token = get_setting(s, "telegram_token")
        chat = get_setting(s, "error_chat_id")
    if not (token and chat):
        return _redirect("/system", "Configure token e chat de ops antes.")
    try:
        if not chat_e_forum(token, chat):
            return _redirect("/system", "O chat de ops nao esta em modo forum.")
        topico = criar_topico(token, chat, nomes[qual])
    except Exception:
        log.exception("Falha ao criar o topico de ops %s", qual)
        topico = None
    if not topico:
        return _redirect("/system", "Nao deu para criar o topico (veja o log).")
    with _sf(request)() as s:
        set_setting(s, qual, str(topico))
        s.commit()
    return _redirect("/system", f"Topico '{nomes[qual]}' criado ({topico}).")
