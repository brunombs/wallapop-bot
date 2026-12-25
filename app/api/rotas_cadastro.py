"""Creating and editing a search from the panel forms."""

from __future__ import annotations

import json
import math
from dataclasses import dataclass, replace
from typing import NamedTuple

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import JSONResponse

from app import busca_local, filtros_busca, municipios
from app.ai.portao import PISO_DO_TETO
from app.api.comum import _redirect, _responder, _sf, campo_de_texto, quer_json
from app.api.rotas_local import _client, _criar_local, _teto_do_form
from app.api.rotas_topicos import _abrir_topico_da_busca
from app.api.routes import _busca_json
from app.centro import centro_efetivo, coordenadas_da_api
from app.config_dinamica import config_efetiva
from app.i18n import _, ngettext
from app.lixo import motivo_de_lixo
from app.models import Search
from app.nova_busca import (
    aviso_de_preco,
    buscar_duplicada,
    detectar_perfil,
    modelos_da_busca,
    nome_sugerido,
)
from app.preferencias import CONJUNTOS
from app.products import get_profile
from app.wallapop.client import WallapopError
from app.wallapop.urlmap import UrlInterpretada, interpretar, params_for_sweep

router = APIRouter()


def _profile_key_valida(key: str) -> bool:
    """Validate the profile key server side; the form value is untrusted."""
    return get_profile(key).key == key


def _erro_de_opcoes(profile_key: str, regras: str | None, margem_pct: int | None) -> str | None:
    if not _profile_key_valida(profile_key):
        return _("Tipo de produto desconhecido: %(tipo)s", tipo=profile_key)
    if regras and regras not in CONJUNTOS:
        return _("Conjunto de regras desconhecido: %(regras)s", regras=regras)
    if margem_pct is not None and not 0 <= margem_pct <= 100:
        return _("Margem invalida: %(valor)s (use 0 a 100)", valor=margem_pct)
    return None


def _cidade_do_form(texto: str) -> dict:
    """Search columns for the city field; blank means the instance's city."""
    if not texto.strip():
        return {"centro_nome": "", "centro_lat": None, "centro_lon": None}
    m = municipios.por_rotulo(texto)
    if m is None:
        cidade = texto.strip()
        raise ValueError(_("Cidade desconhecida: %(cidade)s (escolha uma da lista)", cidade=cidade))
    return {"centro_nome": m.rotulo, "centro_lat": m.lat, "centro_lon": m.lon}


def interpretar_da_request(request: Request, entrada: str, cidade: dict) -> UrlInterpretada:
    """The typed text or URL as a stored URL and API params, without any network call."""
    with _sf(request)() as s:
        # The effective regional center is stored in api_params.
        cfg = config_efetiva(s, request.app.state.cfg)
    if cidade["centro_lat"] is not None:
        cfg = replace(
            cfg, center_lat=str(cidade["centro_lat"]), center_lon=str(cidade["centro_lon"])
        )
    return interpretar(entrada, cfg=cfg)


def _primeira_pagina(request: Request, params: dict[str, str]) -> list[dict]:
    items, _token = _client(request).search_page(params_for_sweep(params, incremental=True))
    return items


def previa_da_url(request: Request, url: str, cidade: dict) -> tuple[dict, list[dict]]:
    """API params of the URL and the items of its first page."""
    params = interpretar_da_request(request, url, cidade).params
    return params, _primeira_pagina(request, params)


def sem_lixo_na_previa(
    anuncios: list[dict], teto_eur: float | None = None
) -> tuple[list[dict], int]:
    """Preview items worth showing, and how many were hidden.

    Same text rules and symbolic-price floor the alert gate uses, plus price 0.
    Only the preview changes: collection and storage are untouched.
    """
    uteis = []
    for anuncio in anuncios:
        preco = anuncio.get("price")
        simbolico = preco is not None and (
            preco <= 0 or (teto_eur is not None and preco < teto_eur * PISO_DO_TETO)
        )
        if simbolico or motivo_de_lixo(anuncio.get("title"), anuncio.get("description")):
            continue
        uteis.append(anuncio)
    return uteis, len(anuncios) - len(uteis)


def _gravar_busca(request: Request, busca: Search) -> int:
    with _sf(request)() as s:
        s.add(busca)
        s.commit()
        return busca.id


def _criar_local_junto(
    request: Request, search_id: int, name: str, raio_km: str, teto_eur: str
) -> str:
    """Local sibling asked on the creation form; returns the message suffix."""
    with _sf(request)() as s:
        cidade = centro_efetivo(s, s.get(Search, search_id), request.app.state.cfg).nome
    # If the local search fails, the main one is kept and the message says so.
    ok, msg_local = _criar_local(
        request,
        search_id,
        busca_local.nome_sugerido(name, cidade),
        raio_km,
        teto_eur,
        busca_local.INTERVALO_PADRAO_MIN,
    )
    return " " + (
        msg_local if ok else _("A busca perto de mim nao foi criada: %(motivo)s", motivo=msg_local)
    )


async def _ler_form(request: Request):
    return await request.form()


@dataclass
class NovaBusca:
    """What the creation forms send, before validation."""

    name: str
    url: str
    profile_key: str = ""
    chat_id: str = ""
    min_score: int = 70
    interval_minutes: int = 5
    price_drop_pct: int = 10
    teto_eur: str = ""
    margem_pct: int = 25
    variantes_permitidas: str = ""
    regras: str = ""
    filtros: str = ""
    bloquear_vendedor_suspeito: bool = False
    sensor: bool = False
    notify_backlog: bool = False
    criar_local: bool = False
    raio_km: str = str(busca_local.RAIO_PADRAO_KM)
    cidade: str = ""


def erro_antes_da_previa(nova: NovaBusca) -> str | None:
    """Problems found without calling Wallapop."""
    # No default profile: a generic search would alert on any model under the cap.
    if not nova.profile_key:
        return _("Escolha o tipo de produto. A busca nao foi criada.")
    if erro := _erro_de_opcoes(nova.profile_key, nova.regras, nova.margem_pct):
        return erro
    try:
        _teto_do_form(nova.teto_eur)
    except ValueError:
        return _("Teto invalido: %(valor)s", valor=nova.teto_eur)
    # Validate the local radius before saving anything.
    if nova.criar_local and busca_local.raio_valido(nova.raio_km) is None:
        return _("Raio invalido: %(valor)s (km)", valor=nova.raio_km)
    return None


class Criacao(NamedTuple):
    ok: bool
    msg: str
    # Set when the search already exists, so the page can link to it.
    duplicada_id: int | None = None


def criar_busca(request: Request, nova: NovaBusca) -> Criacao:
    """Validate, preview and save a search."""
    try:
        local_da_busca = _cidade_do_form(nova.cidade)
        lida = interpretar_da_request(request, nova.url, local_da_busca)
    except ValueError as exc:
        return Criacao(False, _("Erro: %(erro)s", erro=exc))
    palavras = lida.params.get("keywords", "")
    # The cap the user typed wins over the one the URL carried.
    teto_digitado = nova.teto_eur.strip()
    teto_da_url = lida.teto_sugerido if not teto_digitado else None
    nova = replace(
        nova,
        name=nova.name.strip() or nome_sugerido(palavras) or _("Nova busca"),
        profile_key=nova.profile_key
        or detectar_perfil(palavras, lida.params.get("category_id", "")),
        teto_eur=teto_digitado or ("" if teto_da_url is None else str(teto_da_url)),
    )
    if erro := erro_antes_da_previa(nova):
        return Criacao(False, erro)
    with _sf(request)() as s:
        duplicada = buscar_duplicada(s, lida.params)
    if duplicada is not None:
        return Criacao(
            False, _("Você já tem esta busca: %(nome)s.", nome=duplicada.name), duplicada.id
        )
    try:
        anuncios = _primeira_pagina(request, lida.params)
    except (ValueError, WallapopError) as exc:
        return Criacao(False, _("Erro: %(erro)s", erro=exc))
    busca = Search(
        name=nova.name,
        url=lida.url,
        api_params=json.dumps(lida.params, ensure_ascii=False),
        chat_id=nova.chat_id.strip(),
        min_score=min(max(nova.min_score, 0), 100),
        interval_minutes=min(max(nova.interval_minutes, 1), 525_600),
        price_drop_pct=max(1, nova.price_drop_pct),
        profile_key=nova.profile_key,
        teto_eur=_teto_do_form(nova.teto_eur),
        margem_pct=nova.margem_pct,
        variantes_permitidas=nova.variantes_permitidas.strip(),
        regras=nova.regras,
        filtros=nova.filtros,
        bloquear_vendedor_suspeito=nova.bloquear_vendedor_suspeito,
        notify_enabled=not nova.sensor,
        notify_backlog=nova.notify_backlog,
        **local_da_busca,
    )
    search_id = _gravar_busca(request, busca)
    # Outside the session: no network calls inside an open transaction.
    _abrir_topico_da_busca(_sf(request), search_id)
    recado = ngettext(
        "Busca criada, %(num)s anuncio na primeira pagina. A primeira leitura comeca no proximo ciclo.",
        "Busca criada, %(num)s anuncios na primeira pagina. A primeira leitura comeca no proximo ciclo.",
        len(anuncios),
    )
    if lida.tinha_preco:
        recado += " " + aviso_de_preco(teto_da_url)
    if nova.criar_local:
        recado += _criar_local_junto(request, search_id, nova.name, nova.raio_km, nova.teto_eur)
    return Criacao(True, recado)


@router.get("/searches/interpretar")
def interpretar_busca(request: Request, texto: str = "", perfil: str = ""):
    """What the creation form fills in for the typed text or URL (no Wallapop call)."""
    try:
        lida = interpretar_da_request(request, texto, {"centro_lat": None, "centro_lon": None})
    except ValueError as exc:
        return JSONResponse({"ok": False, "msg": str(exc)})
    palavras = lida.params.get("keywords", "")
    if not (perfil and _profile_key_valida(perfil)):
        perfil = detectar_perfil(palavras, lida.params.get("category_id", ""))
    marcar, trazidos = modelos_da_busca(perfil, palavras)
    with _sf(request)() as s:
        duplicada = buscar_duplicada(s, lida.params)
    return JSONResponse(
        {
            "ok": True,
            "nome": nome_sugerido(palavras),
            "perfil": perfil,
            "teto": lida.teto_sugerido,
            "aviso_preco": aviso_de_preco(lida.teto_sugerido) if lida.tinha_preco else "",
            "marcar": marcar,
            "trazidos": trazidos,
            "duplicada": (
                {"id": duplicada.id, "nome": duplicada.name} if duplicada is not None else None
            ),
        }
    )


@router.post("/searches")
def create_search(
    request: Request,
    name: str = Form(""),
    url: str = Form(""),
    chat_id: str = Form(""),
    min_score: int = Form(70),
    interval_minutes: int = Form(5),
    price_drop_pct: int = Form(10),
    profile_key: str = Form(""),
    teto_eur: str = Form(""),
    margem_pct: int = Form(25),
    variantes_permitidas: str = Form(""),
    regras: str = Form(""),
    bloquear_vendedor_suspeito: bool = Form(True),
    sensor: bool = Form(False),
    notify_backlog: bool = Form(False),
    criar_local: bool = Form(False),
    raio_km: str = Form(str(busca_local.RAIO_PADRAO_KM)),
    cidade: str = Form(""),
    form=Depends(_ler_form),
):
    filtros = filtros_busca.extrair_do_formulario(form, profile_key) or ""
    nova = NovaBusca(
        name=name,
        url=url,
        chat_id=chat_id,
        min_score=min_score,
        interval_minutes=interval_minutes,
        price_drop_pct=price_drop_pct,
        profile_key=profile_key,
        teto_eur=teto_eur,
        margem_pct=margem_pct,
        variantes_permitidas=variantes_permitidas,
        regras=regras,
        filtros=filtros,
        bloquear_vendedor_suspeito=bloquear_vendedor_suspeito,
        sensor=sensor,
        notify_backlog=notify_backlog,
        criar_local=criar_local,
        raio_km=raio_km,
        cidade=cidade,
    )
    criacao = criar_busca(request, nova)
    resposta = _redirect("/searches", criacao.msg, erro=not criacao.ok)
    if criacao.duplicada_id:
        resposta.headers["location"] += f"&ver={criacao.duplicada_id}"
    return resposta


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


def _validar_edicao(
    profile_key: str,
    regras: str | None,
    margem_pct: int | None,
    teto_eur: str | None,
    raio_km: str | None,
) -> tuple[str | None, int | None, int | None]:
    """(error, price cap, radius); the last two only count when there is no error."""
    erro = _erro_de_opcoes(profile_key, regras, margem_pct)
    if erro:
        return erro, None, None
    try:
        teto = _teto_do_form(teto_eur) if teto_eur is not None else None
    except ValueError:
        return _("Teto invalido: %(valor)s", valor=teto_eur), None, None
    if raio_km is None:
        return None, teto, None
    raio = busca_local.raio_valido(raio_km)
    if raio is None:
        return _("Raio invalido: %(valor)s (km)", valor=raio_km), None, None
    return None, teto, raio


def _opcionais_enviados(
    teto_eur: str | None,
    teto: int | None,
    margem_pct: int | None,
    variantes_permitidas: str | None,
    regras: str | None,
) -> dict:
    """A missing field means "no change"; a present empty cap means "no cap"."""
    campos = {}
    if teto_eur is not None:
        campos["teto_eur"] = teto
    if margem_pct is not None:
        campos["margem_pct"] = margem_pct
    if variantes_permitidas is not None:
        campos["variantes_permitidas"] = variantes_permitidas.strip()
    if regras is not None:
        campos["regras"] = regras
    return campos


def _aplicar_edicao(
    search: Search, campos: dict, raio: int | None, telegram_topic_id: str
) -> tuple[bool, bool]:
    """Write the form onto the search; returns (changed chat, sensor started alerting)."""
    if raio is not None and search.origem_id is not None and busca_local.raio_de(search.api_params):
        _muda_o_raio(search, raio)
    era_sensor = not search.notify_enabled
    # Old chat, read before overwriting; see `trocou_de_chat` below.
    chat_antigo = search.chat_id or ""
    for campo, valor in campos.items():
        setattr(search, campo, valor)
    trocou_de_chat = search.chat_id != chat_antigo
    # Thread ids are only valid in their own group, and the form prefills
    # the old topic. On a chat change, reset it to None so the search
    # inherits the new chat's topic instead of a foreign id.
    if trocou_de_chat:
        search.telegram_topic_id = None
    else:
        search.telegram_topic_id = _topico_do_formulario(telegram_topic_id)
    return trocou_de_chat, era_sensor and search.notify_enabled


@router.post("/searches/{search_id}/update")
def update_search(
    request: Request,
    search_id: int,
    name: str = campo_de_texto("name", obrigatorio=True),
    chat_id: str = campo_de_texto("chat_id", obrigatorio=True),
    min_score: int = Form(...),
    interval_minutes: int = Form(...),
    price_drop_pct: int = Form(...),
    profile_key: str = Form("generico"),
    teto_eur: str | None = campo_de_texto("teto_eur"),
    margem_pct: int | None = Form(None),
    variantes_permitidas: str | None = campo_de_texto("variantes_permitidas"),
    regras: str | None = campo_de_texto("regras"),
    bloquear_vendedor_suspeito: bool = Form(False),
    sensor: bool = Form(False),
    notify_backlog: bool = Form(False),
    telegram_topic_id: str = Form(""),
    raio_km: str | None = campo_de_texto("raio_km"),
    cidade: str | None = campo_de_texto("cidade"),
    form=Depends(_ler_form),
):
    def recusa(msg: str, status: int | None = None):
        return _responder(request, "/searches", msg, ok=False, status=status)

    # `Form()` turned the blank into None, which would keep the old margin.
    if form.get("margem_pct") == "":
        return recusa(_("a margem vai de 0 a 100"))
    # The JS shows what was typed, so in JSON mode out-of-range values are
    # rejected instead of silently clamped.
    if quer_json(request):
        erro = _erro_estrito(
            name, min_score, interval_minutes, price_drop_pct, teto_eur, margem_pct
        )
        if erro:
            return recusa(erro)
    erro, teto, raio = _validar_edicao(profile_key, regras, margem_pct, teto_eur, raio_km)
    if erro:
        return recusa(erro)
    try:
        local_da_busca = None if cidade is None else _cidade_do_form(cidade)
    except ValueError as exc:
        return recusa(str(exc))
    campos = {
        "name": name.strip(),
        "chat_id": chat_id.strip(),
        "min_score": min(max(min_score, 0), 100),
        "interval_minutes": min(max(interval_minutes, 1), 525_600),
        "price_drop_pct": max(1, price_drop_pct),
        # Plain checkbox: the form always sends it, so missing means unchecked.
        "bloquear_vendedor_suspeito": bloquear_vendedor_suspeito,
        # Applies to new listings only; existing ones keep the profile of the
        # first search that saw them.
        "profile_key": profile_key,
        "notify_enabled": not sensor,
        "notify_backlog": notify_backlog,
    }
    campos |= _opcionais_enviados(teto_eur, teto, margem_pct, variantes_permitidas, regras)
    filtros = filtros_busca.extrair_do_formulario(form, profile_key)
    if filtros is not None:
        campos["filtros"] = filtros
    with _sf(request)() as s:
        search = s.get(Search, search_id)
        if search is None:
            return recusa(_("Busca nao encontrada."), status=404)
        trocou_de_chat, virou_alerta = _aplicar_edicao(search, campos, raio, telegram_topic_id)
        if local_da_busca is not None:
            _mudar_cidade(s, search, local_da_busca, request.app.state.cfg)
        s.commit()
    # A sensor that starts alerting gets its topic now, outside the transaction.
    if virou_alerta:
        _abrir_topico_da_busca(_sf(request), search_id)
    recado = _("Busca atualizada.")
    if trocou_de_chat:
        recado += " " + _("Chat trocado: o topico anterior nao vale no chat novo e foi limpo.")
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
        return _("o nome não pode ficar vazio")
    if teto_eur is not None:
        try:
            if (_teto_bruto(teto_eur) or 0) < 0:
                return _("o teto não pode ser negativo")
        except ValueError:
            pass  # unparseable values are reported elsewhere
    if not 0 <= min_score <= 100:
        return _("a nota vai de 0 a 100")
    if margem_pct is not None and not 0 <= margem_pct <= 100:
        return _("a margem vai de 0 a 100")
    if interval_minutes < 1:
        return _("o intervalo mínimo é 1 minuto")
    if interval_minutes > 525_600:
        return _("o intervalo máximo é 525600 minutos (1 ano)")
    if price_drop_pct < 1:
        return _("a queda mínima é 1%")
    return None


def _teto_bruto(valor: str) -> int | None:
    """Like `_teto_do_form`, without clamping at zero."""
    v = (valor or "").strip().replace(",", ".")
    if not v:
        return None
    numero = float(v)
    if not math.isfinite(numero):
        raise ValueError("teto nao finito")
    return int(numero)


def _mudar_cidade(session, search: Search, cidade: dict, cfg) -> None:
    # Only a real change moves a local search; saving other fields must not.
    if cidade["centro_nome"] == search.centro_nome:
        return
    for campo, valor in cidade.items():
        setattr(search, campo, valor)
    if search.origem_id is not None and busca_local.raio_de(search.api_params):
        lat, lon = coordenadas_da_api(session, search, cfg)
        _mudar_params(search, latitude=lat, longitude=lon)


def _mudar_params(search: Search, **novos: str) -> None:
    search.api_params = json.dumps(json.loads(search.api_params) | novos, ensure_ascii=False)
    # Stored pagination cursors belong to the old params.
    search.full_sweep_cursor = None
    search.incremental_sweep_cursor = None


def _muda_o_raio(search: Search, raio: int) -> None:
    if busca_local.raio_de(search.api_params) == str(raio):
        return
    _mudar_params(search, distance_in_km=str(raio))
    search.url = busca_local.url_com_raio(search.url, raio)


@router.post("/searches/traduzir-filtros")
def traduzir_filtros(
    request: Request,
    profile_key: str = Form("generico"),
    texto: str = Form(""),
):
    """Translate natural-language preferences into structured filter overrides."""
    from app.ai.providers import AllProvidersExhausted, MalformedResponse, pool_efetivo

    if not _profile_key_valida(profile_key):
        return JSONResponse(
            {"ok": False, "msg": _("Tipo de produto desconhecido: %(tipo)s", tipo=profile_key)},
            status_code=400,
        )
    if not texto.strip():
        return JSONResponse(
            {"ok": False, "msg": _("Descreva o que você quer filtrar antes de traduzir.")},
            status_code=400,
        )
    worker = getattr(request.app.state, "worker", None)
    pool_fn = request.app.state.ia_pool_fn
    if pool_fn is not None:
        pool = pool_fn()
    elif worker is not None:
        pool = worker.pool
    else:
        pool = pool_efetivo(_sf(request), request.app.state.cfg)
    if not pool.chain_analyze:
        return JSONResponse(
            {"ok": False, "msg": _("Configure a chave do Gemini em Sistema antes de usar a IA.")},
            status_code=400,
        )
    try:
        filtros = filtros_busca.traduzir_texto(pool, profile_key, texto)
    except AllProvidersExhausted:
        return JSONResponse(
            {"ok": False, "msg": _("A IA não está disponível agora (cota ou erro no provedor).")},
            status_code=503,
        )
    except MalformedResponse:
        return JSONResponse(
            {"ok": False, "msg": _("A IA devolveu uma resposta inválida. Tente reformular.")},
            status_code=502,
        )
    if not filtros:
        return JSONResponse(
            {
                "ok": False,
                "msg": _("Nenhum filtro conhecido foi identificado nesse texto."),
            },
            status_code=200,
        )
    return JSONResponse(
        {
            "ok": True,
            "filtros": filtros,
            "msg": _("Filtros preenchidos. Confira os campos e salve."),
        }
    )
