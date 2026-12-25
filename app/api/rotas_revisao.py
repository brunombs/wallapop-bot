"""Alert review routes: sent, silenced, report and export."""

from __future__ import annotations

from urllib.parse import quote

from fastapi import APIRouter, Form, Request
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, Response
from sqlalchemy import select

from app import fotos, revisao
from app.api.comum import _sf, quer_json, templates
from app.api.menu import _sem_revisao, invalidar_cache
from app.db import utcnow
from app.i18n import _
from app.models import Notification, Search, Silencio

router = APIRouter()

MAX_COMENTARIO = 2000
PREFIXOS_DE_VOLTA = ("/enviados", "/calados", "/revisao")


def _voltar(volta: str, msg: str, padrao: str, *, erro: bool) -> RedirectResponse:
    # Only redirect back to our own pages (no open redirect).
    destino = padrao
    if volta and volta.startswith(PREFIXOS_DE_VOLTA) and "//" not in volta[:2]:
        destino = volta
    # The anchor goes last, or the msg param would never reach the server.
    destino, _, ancora = destino.partition("#")
    sep = "&" if "?" in destino else "?"
    fim = f"#{ancora}" if ancora else ""
    marca = "&erro=1" if erro else ""
    return RedirectResponse(f"{destino}{sep}msg={quote(msg)}{marca}{fim}", status_code=303)


def _resposta(
    request: Request,
    volta: str,
    msg: str,
    padrao: str,
    *,
    ok: bool = True,
    status: int | None = None,
    **extra,
):
    """Redirect for plain forms, or `{ok, msg, ...}` JSON for the panel JS."""
    if quer_json(request):
        return JSONResponse(
            {"ok": ok, "msg": msg, **extra}, status_code=status or (200 if ok else 400)
        )
    return _voltar(volta, msg, padrao, erro=not ok)


def _comentario(texto: str) -> str | None:
    return (texto or "").strip()[:MAX_COMENTARIO] or None


def _buscas(s):
    return s.execute(select(Search).order_by(Search.name, Search.id)).scalars().all()


@router.get("/enviados")
def enviados_page(
    request: Request, busca: int = 0, comentario: str = "sem", pagina: int = 1, msg: str = ""
):
    with _sf(request)() as s:
        linhas = revisao.enviados(s, search_id=busca or None, comentario=comentario, pagina=pagina)
        buscas = _buscas(s)
    return templates.TemplateResponse(
        request=request,
        name="enviados.html",
        context={
            "msg": msg,
            "linhas": linhas,
            "buscas": buscas,
            "busca": busca,
            "comentario": comentario,
            "pagina": pagina,
            "por_pagina": revisao.POR_PAGINA,
        },
    )


@router.post("/enviados/{nid}/comentario")
def comentar_enviado(request: Request, nid: int, comentario: str = Form(""), volta: str = Form("")):
    texto = _comentario(comentario)
    with _sf(request)() as s:
        n = s.get(Notification, nid)
        if n is None:
            return _resposta(
                request, volta, _("Erro: alerta nao encontrado."), "/enviados", ok=False, status=404
            )
        n.comentario = texto
        n.comentado_em = utcnow() if texto else None
        s.commit()
        invalidar_cache(request)
        sem_revisao = _sem_revisao(s, utcnow())
    return _resposta(
        request,
        volta,
        _("Comentario salvo.") if texto else _("Comentario removido."),
        "/enviados",
        id=nid,
        comentario=texto,
        revisado=texto is not None,
        sem_revisao=sem_revisao,
    )


@router.get("/enviados/{nid}/foto")
def foto_do_alerta(request: Request, nid: int):
    with _sf(request)() as s:
        n = s.get(Notification, nid)
        if n is None:
            return Response(status_code=404)
        status, url = n.foto_status, n.photo_url
    cfg = request.app.state.cfg
    caminho = fotos.caminho_da_foto(cfg, nid)
    if status == "ok" and caminho.is_file():
        # SQLite reuses the id of a deleted last row, so this URL may get another
        # photo: not immutable, and revalidated by ETag once the day is over.
        cache = {"Cache-Control": "private, max-age=86400"}
        resposta = FileResponse(
            caminho, media_type="image/jpeg", headers=cache, stat_result=caminho.stat()
        )
        etag = resposta.headers["etag"]
        if etag in request.headers.get("if-none-match", ""):
            return Response(status_code=304, headers={**cache, "ETag": etag})
        return resposta
    if fotos.url_permitida(url):
        return RedirectResponse(url, status_code=302)
    return Response(status_code=404)


@router.get("/calados")
def calados_page(
    request: Request,
    busca: int = 0,
    motivo: str = "",
    marca: str = "sem",
    variante: int = 0,
    pagina: int = 1,
    msg: str = "",
):
    with _sf(request)() as s:
        linhas = revisao.calados(
            s,
            search_id=busca or None,
            motivo=motivo or None,
            marca=marca,
            ver_variante=bool(variante),
            pagina=pagina,
        )
        contagem = revisao.contagem_de_calados_por_motivo(s, dias=7)
        buscas = _buscas(s)
    return templates.TemplateResponse(
        request=request,
        name="calados.html",
        context={
            "msg": msg,
            "linhas": linhas,
            "buscas": buscas,
            "contagem": contagem,
            "busca": busca,
            "motivo": motivo,
            "marca": marca,
            "variante": variante,
            "pagina": pagina,
            "por_pagina": revisao.POR_PAGINA,
        },
    )


@router.post("/calados/{sid}")
def comentar_calado(
    request: Request,
    sid: int,
    comentario: str = Form(""),
    devia_avisar: str = Form(""),
    volta: str = Form(""),
):
    texto = _comentario(comentario)
    with _sf(request)() as s:
        x = s.get(Silencio, sid)
        if x is None:
            return _resposta(
                request,
                volta,
                _("Erro: silencio nao encontrado."),
                "/calados",
                ok=False,
                status=404,
            )
        x.comentario = texto
        x.devia_avisar = True if devia_avisar == "1" else None
        x.comentado_em = utcnow() if (texto or x.devia_avisar) else None
        s.commit()
        devia = bool(x.devia_avisar)
    return _resposta(
        request,
        volta,
        _("Revisao salva."),
        "/calados",
        id=sid,
        comentario=texto,
        devia_avisar=devia,
        revisado=bool(texto or devia),
    )


@router.get("/revisao")
def revisao_page(request: Request, dias: int = 30, msg: str = ""):
    dias = max(1, min(dias, 365))
    with _sf(request)() as s:
        por_busca = revisao.resumo_por_busca(s, dias=dias)
        por_motivo = revisao.resumo_por_motivo(s, dias=dias)
        totais = revisao.totais_do_resumo(s, dias=dias, linhas=por_busca)
    arquivos, tamanho = fotos.uso_em_disco(request.app.state.cfg)
    return templates.TemplateResponse(
        request=request,
        name="revisao.html",
        context={
            "msg": msg,
            "dias": dias,
            "por_busca": por_busca,
            "por_motivo": por_motivo,
            "totais": totais,
            "fotos_arquivos": arquivos,
            "fotos_mb": tamanho / 1_000_000,
        },
    )


@router.get("/revisao/export.json")
def exportar_revisao(request: Request, dias: int = 60):
    dias = max(1, min(dias, 3650))
    with _sf(request)() as s:
        dados = revisao.exportar(s, dias=dias)
    nome = f"revisao-{utcnow().strftime('%Y-%m-%d')}.json"
    return JSONResponse(dados, headers={"Content-Disposition": f'attachment; filename="{nome}"'})
