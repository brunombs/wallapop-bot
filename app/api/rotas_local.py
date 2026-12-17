"""The local sibling of a search, limited to a radius around home."""

from __future__ import annotations

import json
import math

from fastapi import APIRouter, Form, Request
from sqlalchemy import select

from app import busca_local, municipios
from app.api.comum import _redirect, _sf
from app.api.rotas_topicos import _abrir_topico_da_busca
from app.centro import coordenadas_da_api
from app.config_dinamica import cfg_do_cliente
from app.i18n import _
from app.models import Search
from app.wallapop.client import WallapopClient, WallapopError
from app.wallapop.urlmap import params_for_sweep

router = APIRouter()


def _client(request: Request):
    """Client for the search preview, sharing the worker's request gate."""
    factory = request.app.state.client_factory
    if factory is not None:
        return factory()
    cfg = cfg_do_cliente(request.app.state.sf, request.app.state.cfg)
    return WallapopClient(cfg, gate=request.app.state.gate)


def _teto_do_form(valor: str) -> int | None:
    """Blank means no price cap (None); 0 is a real cap.

    Unparseable input raises instead of silently becoming None.
    """
    v = (valor or "").strip().replace(",", ".")
    if not v:
        return None
    numero = float(v)
    if not math.isfinite(numero):
        raise ValueError("teto nao finito")
    return max(int(numero), 0)


@router.get("/municipios")
def sugerir_municipios(q: str = ""):
    """Options for the city fields."""
    return [m.rotulo for m in municipios.buscar(q)]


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
    ok, msg = _criar_local(request, search_id, name, raio_km, teto_eur, interval_minutes)
    return _redirect("/searches", msg, erro=not ok)


def _criar_local(
    request: Request, search_id: int, name: str, raio_km: str, teto_eur: str, interval_minutes: int
) -> tuple[bool, str]:
    """Create the local sibling and return (ok, message); callers build the response."""
    raio = busca_local.raio_valido(raio_km)
    if raio is None:
        return False, _("Raio invalido: %(valor)s (km)", valor=raio_km)
    try:
        teto = _teto_do_form(teto_eur)
    except ValueError:
        return False, _("Teto invalido: %(valor)s", valor=teto_eur)
    with _sf(request)() as s:
        origem = s.get(Search, search_id)
        recusa = _recusa_da_local(s, origem)
        if recusa:
            return False, recusa
        lat, lon = coordenadas_da_api(s, origem, request.app.state.cfg)
        try:
            params = busca_local.params_locais(json.loads(origem.api_params), raio, lat, lon)
        except (ValueError, TypeError, AttributeError):
            return False, _("Os parametros da busca de origem estao ilegiveis.")
    try:
        items, _token = _client(request).search_page(params_for_sweep(params, incremental=True))
    except (ValueError, WallapopError) as exc:
        return False, _("Erro: %(erro)s", erro=exc)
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
            filtros=origem.filtros,
            centro_nome=origem.centro_nome,
            centro_lat=origem.centro_lat,
            centro_lon=origem.centro_lon,
            bloquear_vendedor_suspeito=origem.bloquear_vendedor_suspeito,
            # Few listings near home, so existing ones also alert.
            notify_enabled=True,
            notify_backlog=True,
        )
        s.add(local)
        s.commit()
        local_id = local.id
    _abrir_topico_da_busca(_sf(request), local_id)
    return True, _(
        "Busca perto de mim criada (%(raio)s km), %(n)s anuncios "
        "de hoje na previa. A primeira leitura comeca no proximo ciclo.",
        raio=raio,
        n=len(items),
    )


def _recusa_da_local(session, origem: Search | None) -> str | None:
    if origem is None or origem.archived:
        return _("Busca nao encontrada.")
    if origem.origem_id is not None:
        return _("Esta busca ja e perto de mim.")
    existente = (
        session.execute(
            select(Search.id).where(Search.origem_id == origem.id, Search.archived.is_(False))
        )
        .scalars()
        .first()
    )
    if existente is not None:
        return _("Esta busca ja tem uma busca perto de mim.")
    return None
