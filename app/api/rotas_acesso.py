"""Login, first access and logout."""

from __future__ import annotations

import secrets

from fastapi import APIRouter, Form, Request
from fastapi.responses import RedirectResponse
from sqlalchemy.exc import IntegrityError

from app import auth
from app.api.comum import _sf, templates
from app.api.seguranca import veio_por_https
from app.i18n import N_, _

router = APIRouter()

MUITAS = N_("Muitas tentativas. Espere 15 minutos.")
HOSTS_LOCAIS = {"localhost", "127.0.0.1", "::1"}


def _ir(url: str) -> RedirectResponse:
    return RedirectResponse(url, status_code=303)


def _ip(request: Request) -> str:
    encaminhado = (request.headers.get("x-forwarded-for") or "").split(",")[0].strip()
    if encaminhado:
        return encaminhado
    return request.client.host if request.client else "?"


def _tela(request: Request, modo: str, erro: str = "", usuario: str = "", status: int = 200):
    exposto = not veio_por_https(request.scope) and request.url.hostname not in HOSTS_LOCAIS
    return templates.TemplateResponse(
        request=request,
        name="acesso.html",
        context={
            "modo": modo,
            "erro": erro,
            "usuario": usuario,
            "sem_https": exposto,
            "senha_minima": auth.SENHA_MINIMA,
        },
        status_code=status,
    )


def _fora_do_lugar(request: Request, tela: str) -> RedirectResponse | None:
    """Redirect when this screen does not apply to the current state."""
    if not request.app.state.cfg.auth:
        return _ir("/searches")
    with _sf(request)() as s:
        tem_conta = auth.dono(s) is not None
    if tela == "login":
        return None if tem_conta else _ir("/setup/conta")
    return _ir("/login") if tem_conta else None


@router.get("/login")
def login_page(request: Request):
    if destino := _fora_do_lugar(request, "login"):
        return destino
    if auth.esta_logado(request):
        return _ir("/searches")
    return _tela(request, "login")


@router.post("/login")
def login(request: Request, usuario: str = Form(""), senha: str = Form("")):
    if destino := _fora_do_lugar(request, "login"):
        return destino
    tentativas = request.app.state.tentativas
    if not tentativas.reservar(_ip(request)):
        return _tela(request, "login", _(MUITAS), status=429)
    with _sf(request)() as s:
        linha = auth.autenticar(s, usuario.strip(), senha)
    if linha is None:
        return _tela(request, "login", _("Usuário ou senha inválidos."), usuario, status=401)
    tentativas.limpar(_ip(request))
    auth.abrir_sessao(request, linha)
    return _ir("/searches")


@router.get("/setup/conta")
def setup_page(request: Request):
    return _fora_do_lugar(request, "conta") or _tela(request, "conta")


@router.post("/setup/conta")
def criar_conta(
    request: Request,
    token: str = Form(""),
    usuario: str = Form(""),
    senha: str = Form(""),
    confirmacao: str = Form(""),
):
    if destino := _fora_do_lugar(request, "conta"):
        return destino
    usuario = usuario.strip()

    def recusar(erro: str, status: int = 400):
        return _tela(request, "conta", erro, usuario, status)

    tentativas = request.app.state.tentativas
    if not tentativas.reservar(_ip(request)):
        return recusar(_(MUITAS), 429)
    esperado = request.app.state.token_instalacao or ""
    if not (esperado and secrets.compare_digest(token.strip().encode(), esperado.encode())):
        return recusar(_("Token de instalação inválido. Ele está no log do bot."), 403)
    tentativas.limpar(_ip(request))
    if not usuario:
        return recusar(_("Informe o usuário."))
    if len(senha) < auth.SENHA_MINIMA:
        return recusar(_("A senha precisa de pelo menos %(n)s caracteres.", n=auth.SENHA_MINIMA))
    if senha != confirmacao:
        return recusar(_("As duas senhas são diferentes."))
    try:
        with _sf(request)() as s:
            linha = auth.criar_dono(s, usuario, senha)
    except IntegrityError:
        return _ir("/login")
    request.app.state.token_instalacao = None
    auth.abrir_sessao(request, linha)
    return _ir("/setup")


@router.post("/logout")
def logout(request: Request):
    request.session.clear()
    return _ir("/login")
