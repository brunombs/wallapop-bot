"""Panel middlewares: security headers, session cookie and CSRF."""

from __future__ import annotations

import hmac
import secrets
from urllib.parse import urlsplit

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse
from starlette.datastructures import MutableHeaders
from starlette.middleware.sessions import SessionMiddleware

from app.auth import SESSAO_S, SessaoExpirada
from app.i18n import _

CAMPO = "csrf_token"
CABECALHO = "x-csrf-token"
# The panel posts short forms; anything near this is not from it.
CORPO_MAXIMO = 1024 * 1024

CABECALHOS = {
    "X-Frame-Options": "DENY",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "same-origin",
    # Inline styles draw the usage bars; listing photos come from Wallapop's CDN.
    "Content-Security-Policy": (
        "default-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' https:; "
        "frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
    ),
}


def token_csrf(request: Request) -> str:
    """Token of this session, created on first use."""
    token = request.session.get("csrf")
    if not token:
        token = request.session["csrf"] = secrets.token_urlsafe(32)
    return token


class Cabecalhos:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)

        async def enviar(mensagem):
            if mensagem["type"] == "http.response.start":
                cabecalhos = MutableHeaders(scope=mensagem)
                for nome, valor in CABECALHOS.items():
                    cabecalhos[nome] = valor
            await send(mensagem)

        await self.app(scope, receive, enviar)


class Sessao:
    """Signed cookie session; `Secure` only when the request came over HTTPS."""

    def __init__(self, app, chave: str):
        opcoes = {"secret_key": chave, "session_cookie": "sessao", "max_age": SESSAO_S}
        self._http = SessionMiddleware(app, **opcoes)
        self._https = SessionMiddleware(app, https_only=True, **opcoes)

    async def __call__(self, scope, receive, send):
        alvo = self._https if scope["type"] == "http" and veio_por_https(scope) else self._http
        await alvo(scope, receive, send)


def veio_por_https(scope) -> bool:
    # A proxy in another container is not trusted by uvicorn, so the header is
    # read here. Forging it only makes the sender's own cookie stricter.
    return scope.get("scheme") == "https" or (b"x-forwarded-proto", b"https") in scope["headers"]


def _origem_confere(request: Request) -> bool:
    """Only host and port: behind a TLS proxy the scheme differs."""
    origem = request.headers.get("origin")
    return origem is None or urlsplit(origem).netloc == request.headers.get("host")


def _repetir(corpo: bytes, receive):
    """A `receive` that delivers the already read body again."""
    entregue = False

    async def receber():
        nonlocal entregue
        if entregue:
            return await receive()
        entregue = True
        return {"type": "http.request", "body": corpo, "more_body": False}

    return receber


class CSRF:
    """Refuse writes without the session token, in the header or in the form."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["method"] in ("GET", "HEAD", "OPTIONS"):
            return await self.app(scope, receive, send)
        request = Request(scope)
        if not _origem_confere(request):
            return await _recusa(request)(scope, receive, send)
        recebido = request.headers.get(CABECALHO)
        if recebido is None:
            corpo = bytearray()
            mais = True
            while mais:
                mensagem = await receive()
                corpo += mensagem.get("body", b"")
                mais = mensagem.get("more_body", False)
                if len(corpo) > CORPO_MAXIMO:
                    resposta = PlainTextResponse(_("corpo grande demais"), status_code=413)
                    return await resposta(scope, receive, send)
            recebido = await _do_formulario(scope, bytes(corpo), receive)
            receive = _repetir(bytes(corpo), receive)
        esperado = request.session.get("csrf")
        if not (
            esperado and recebido and hmac.compare_digest(esperado.encode(), recebido.encode())
        ):
            return await _recusa(request)(scope, receive, send)
        await self.app(scope, receive, send)


async def _do_formulario(scope, corpo: bytes, receive) -> str | None:
    try:
        async with Request(scope, _repetir(corpo, receive)).form() as form:
            valor = form.get(CAMPO)
    except Exception:  # a malformed body simply carries no token
        return None
    return valor if isinstance(valor, str) else None


def _recusa(request: Request):
    msg = _("Pedido recusado: a página expirou. Recarregue e tente de novo.")
    if "application/json" in request.headers.get("accept", ""):
        return JSONResponse({"ok": False, "msg": msg}, status_code=403)
    return HTMLResponse(
        f'<!DOCTYPE html><meta charset="utf-8"><p>{msg}</p><p><a href="/">{_("voltar ao painel")}</a></p>',
        status_code=403,
    )


def _sessao_expirada(_request: Request, _exc: SessaoExpirada) -> JSONResponse:
    msg = _("sessão expirada: recarregue a página e entre de novo")
    return JSONResponse({"ok": False, "msg": msg}, status_code=401)


def instalar(app: FastAPI, chave: str) -> None:
    """The last middleware added is the outermost one."""
    app.add_exception_handler(SessaoExpirada, _sessao_expirada)
    app.add_middleware(CSRF)
    app.add_middleware(Sessao, chave=chave)
    app.add_middleware(Cabecalhos)
