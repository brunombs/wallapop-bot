"""Searches page: the list, each row's state, pause and rebaseline."""

from __future__ import annotations

from datetime import UTC, timedelta

from fastapi import APIRouter, Request
from fastapi.responses import RedirectResponse
from sqlalchemy import func, select

from app import assistente, busca_local, filtros_busca, limites
from app.api.comum import _redirect, _responder, _sf, quer_json, templates
from app.api.glossario import DICAS, ha
from app.api.rotas_topicos import _topico_a_fechar
from app.centro import centro_da_instancia, centro_da_propria_busca
from app.db import MADRID, utcnow
from app.i18n import _, data_curta, ngettext
from app.models import Notification, Search
from app.nova_busca import variantes_fora_dos_botoes
from app.products import all_profiles

router = APIRouter()


@router.get("/")
def root(request: Request):
    with _sf(request)() as s:
        destino = assistente.inicio(s)
    return RedirectResponse(destino, status_code=303)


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
    return data_curta(_madri(quando))


def _hora_de_madri(quando, agora=None) -> str:
    """'15:30' for today, else '11/12 15:30', in Madrid time."""
    local = _madri(quando)
    hoje = _madri(agora or utcnow())
    return local.strftime("%H:%M") if local.date() == hoje.date() else data_curta(local)


def _resumo_da_busca(search: Search) -> str:
    if search.teto_eur is not None:
        return _("paga até %(teto)s €", teto=search.teto_eur)
    return _("nota ≥ %(nota)s", nota=search.min_score)


def dados_da_busca(session, search: Search, alertas: int = 0) -> dict:
    """JSON-ready data for a search row, used by the template and the JS.

    `estado` is one of pausada, bloqueada, baseline, sensor, ativa, in that
    order of priority.
    """
    agora = utcnow()
    dica = ""
    if not search.active:
        estado, ponto, texto = "pausada", "desconhecido", _("pausada")
    elif limites.busca_bloqueada(search, agora):
        estado, ponto = "bloqueada", "atencao"
        texto = _("bloqueada até %(quando)s", quando=_hora_de_madri(search.blocked_until, agora))
    elif not search.baseline_done:
        estado, ponto, texto, dica = (
            "baseline",
            "atencao",
            _("primeira leitura em andamento"),
            "baseline",
        )
    elif not search.notify_enabled:
        estado, ponto, texto, dica = "sensor", "sensor", _("só coleta preços"), "sensor"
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
        "dica": _(DICAS[dica]) if dica else "",
        "sr": _("alertando") if estado == "ativa" else "",
        "resumo": _resumo_da_busca(search),
        "alertas": alertas,
        "alertas_texto": ngettext("%(num)s alerta em 7 dias", "%(num)s alertas em 7 dias", alertas),
        "quando": _("verificada %(quando)s", quando=ha(quando))
        if quando
        else _("ainda não verificada"),
        "quando_titulo": _data_de_madri(quando) if quando else "",
        "pausada": not search.active,
        "topico": "" if topico is None else str(topico),
        "fecha_topico": _topico_a_fechar(session, search) is not None,
    }


@router.get("/searches")
def searches_page(request: Request, msg: str = "", ver: int = 0):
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
        centro_instancia = centro_da_instancia(s, request.app.state.cfg)
        nomes_locais = {
            x.id: busca_local.nome_sugerido(
                x.name, (centro_da_propria_busca(x) or centro_instancia).nome
            )
            for x in searches
            if x.origem_id is None
        }
    # Searches that already have a live local sibling get no "create local" button.
    com_local = {x.origem_id for x in searches if x.origem_id is not None}
    raios = {x.id: busca_local.raio_de(x.api_params) for x in searches if x.origem_id is not None}
    filtros_por_busca = {x.id: filtros_busca.filtros_efetivos(x) for x in searches}
    extras_variantes = {
        x.id: variantes_fora_dos_botoes(x.profile_key, x.variantes_permitidas) for x in searches
    }
    filtros_padrao = {
        p.key: {d.chave: d.valor_padrao(p.key) for d in filtros_busca.DEFINICOES}
        for p in all_profiles()
    }
    return templates.TemplateResponse(
        request=request,
        name="searches.html",
        context={
            "msg": msg,
            "ver": ver if any(x.id == ver for x in searches) else 0,
            "extras_variantes": extras_variantes,
            "linhas": linhas,
            "arquivadas": arquivadas,
            "perfis": all_profiles(),
            "com_local": com_local,
            "raios": raios,
            "nomes_locais": nomes_locais,
            "raio_padrao": busca_local.RAIO_PADRAO_KM,
            "intervalo_local": busca_local.INTERVALO_PADRAO_MIN,
            "definicoes_filtros": filtros_busca.DEFINICOES,
            "filtros_por_busca": filtros_por_busca,
            "filtros_padrao": filtros_padrao,
            "modelos_por_perfil": filtros_busca.MODELOS_POR_PERFIL,
        },
    )


def _busca_json(request: Request, search_id: int) -> dict | None:
    """Fresh row data for a search, read after saving."""
    with _sf(request)() as s:
        search = s.get(Search, search_id)
        if search is None:
            return None
        return dados_da_busca(s, search, alertas_7_dias(s).get(search_id, 0))


@router.post("/searches/{search_id}/toggle")
def toggle_search(request: Request, search_id: int):
    with _sf(request)() as s:
        search = s.get(Search, search_id)
        if search is None:
            msg = _("Busca nao encontrada.")
            return _responder(request, "/searches", msg, ok=False, status=404)
        search.active = not search.active
        s.commit()
        msg = _("Busca retomada.") if search.active else _("Busca pausada.")
    return _responder(
        request,
        "/searches",
        msg,
        busca=_busca_json(request, search_id) if quer_json(request) else None,
    )


@router.post("/searches/{search_id}/rebaseline")
def rebaseline_search(request: Request, search_id: int):
    with _sf(request)() as s:
        search = s.get(Search, search_id)
        if search is None:
            return _redirect("/searches", _("Busca nao encontrada."))
        search.baseline_done = False
        s.commit()
    return _redirect("/searches", _("A primeira leitura sera refeita no proximo ciclo."))
