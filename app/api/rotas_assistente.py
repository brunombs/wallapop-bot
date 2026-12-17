"""The setup wizard: one short screen per step, each one skippable."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import RedirectResponse

from app import assistente, telegram_setup
from app.api.comum import _formulario, _redirect, _sf, mascarar, templates
from app.api.rotas_cadastro import (
    NovaBusca,
    criar_busca,
    erro_antes_da_previa,
    interpretar_da_request,
    previa_da_url,
    sem_lixo_na_previa,
)
from app.api.rotas_local import _teto_do_form
from app.api.rotas_sistema import executar_teste_ia, salvar_config_ia
from app.config_dinamica import config_efetiva
from app.i18n import N_, _, ngettext
from app.nova_busca import detectar_perfil
from app.products import all_profiles
from app.settings_store import get_setting, set_settings
from app.telegram import send_test
from app.wallapop.client import WallapopError

router = APIRouter()

NOMES = {"regiao": N_("Região"), "ia": N_("IA"), "telegram": "Telegram", "busca": N_("Busca")}
TITULOS = {
    "regiao": N_("Idioma e região"),
    "ia": N_("Inteligência artificial"),
    "telegram": "Telegram",
    "busca": N_("Primeira busca"),
}
# Ads shown by the preview of the first search.
AMOSTRA = 5


def _url(passo: str) -> str:
    return f"/setup/{passo}"


def _erro(passo: str, msg: str) -> RedirectResponse:
    return _redirect(_url(passo), msg, erro=True)


def _seguir(request: Request, passo: str, msg: str = "") -> RedirectResponse:
    with _sf(request)() as s:
        seguinte = assistente.avancar(s, passo)
    destino = _url(seguinte) if seguinte else "/searches"
    return _redirect(destino, msg) if msg else RedirectResponse(destino, status_code=303)


def _ctx_regiao(request: Request, s) -> dict:
    cfg = config_efetiva(s, request.app.state.cfg)
    return {
        "idiomas": assistente.IDIOMAS,
        "idioma": assistente.idioma(s),
        "centro_nome": cfg.centro_nome,
    }


def _ctx_ia(request: Request, s) -> dict:
    cfg = config_efetiva(s, request.app.state.cfg)
    return {
        "chave_gemini": mascarar(cfg.gemini_api_key),
        "cadeia": cfg.gemini_analyze_models,
    }


def _ctx_telegram(request: Request, s) -> dict:
    avisos = get_setting(s, "telegram_chat_id")
    erros = get_setting(s, "error_chat_id")
    opcoes = {g.chat_id: g.titulo for g in telegram_setup.grupos_vistos(s)}
    # Saved chats stay selectable even if nothing was detected this time.
    for chat in (avisos, erros):
        if chat:
            opcoes.setdefault(chat, chat)
    return {
        "token": mascarar(get_setting(s, "telegram_token")),
        "grupos": opcoes,
        "chat_avisos": avisos or (next(iter(opcoes)) if len(opcoes) == 1 else ""),
        "chat_erros": "" if erros == avisos else erros,
    }


def _ctx_busca(request: Request, s) -> dict:
    return {"perfis": all_profiles()}


_CONTEXTOS = {
    "regiao": _ctx_regiao,
    "ia": _ctx_ia,
    "telegram": _ctx_telegram,
    "busca": _ctx_busca,
}


def _tela(request: Request, passo: str, msg: str = "", **extra):
    with _sf(request)() as s:
        contexto = _CONTEXTOS[passo](request, s)
    return templates.TemplateResponse(
        request=request,
        name="assistente.html",
        context={
            "msg": msg,
            "passo": passo,
            "passos": NOMES,
            "titulo": TITULOS[passo],
            **contexto,
            **extra,
        },
    )


@router.get("/setup")
def retomar(request: Request):
    with _sf(request)() as s:
        passo = assistente.passo_atual(s)
    return RedirectResponse(_url(passo), status_code=303)


@router.get("/setup/{passo}")
def tela_do_passo(request: Request, passo: str, msg: str = ""):
    if passo not in assistente.PASSOS:
        raise HTTPException(status_code=404, detail=_("passo desconhecido"))
    return _tela(request, passo, msg)


@router.post("/setup/pular")
def pular(request: Request, passo: str = Form(...)):
    if passo not in assistente.PASSOS:
        raise HTTPException(status_code=400, detail=_("passo desconhecido"))
    return _seguir(request, passo)


@router.post("/setup/sair")
def sair(request: Request):
    with _sf(request)() as s:
        assistente.encerrar(s)
    return _redirect("/searches", _("Assistente encerrado. Dá para refazer em Sistema."))


@router.post("/setup/regiao")
def salvar_regiao(request: Request, idioma: str = Form(""), centro_nome: str = Form("")):
    if idioma not in assistente.IDIOMAS:
        return _erro("regiao", _("Erro: idioma desconhecido: %(idioma)s", idioma=idioma))
    if centro_nome.strip():
        # An unknown city is refused here, before the language is saved.
        ok, msg = salvar_config_ia(request, {"centro_nome": centro_nome.strip()})
        if not ok:
            return _erro("regiao", msg)
    with _sf(request)() as s:
        set_settings(s, {assistente.CHAVE_IDIOMA: idioma})
    return _seguir(request, "regiao")


@router.post("/setup/ia")
def salvar_ia_do_assistente(request: Request, form: dict = Depends(_formulario)):
    ok, msg = salvar_config_ia(request, form)
    if not ok:
        return _erro("ia", msg)
    with _sf(request)() as s:
        chave = config_efetiva(s, request.app.state.cfg).gemini_api_key
    if not chave:
        return _erro("ia", _("Erro: cole a chave do Gemini ou clique em Pular."))
    if form.get("acao") == "testar":
        ok, msg = executar_teste_ia(request)
        return _redirect(_url("ia"), msg, erro=not ok)
    return _seguir(request, "ia")


def _guardar_token(request: Request, digitado: str) -> str:
    """Save a newly typed bot token and return the one in use.

    Telegram is asked first, so a refused token never replaces a good one.
    """
    with _sf(request)() as s:
        atual = get_setting(s, "telegram_token")
    if not digitado or digitado == atual:
        return atual
    telegram_setup.nome_do_bot(digitado, http=request.app.state.telegram_http)
    with _sf(request)() as s:
        # Recorded groups and the update offset belong to the previous bot.
        telegram_setup.esquecer_grupos(s)
        set_settings(s, {"telegram_token": digitado, "tg_offset": "0"})
    return digitado


def _testar_token(request: Request, token: str) -> str:
    nome = telegram_setup.nome_do_bot(token, http=request.app.state.telegram_http)
    return _("Token válido: @%(nome)s.", nome=nome)


def _detectar(request: Request, token: str) -> str:
    with _sf(request)() as s:
        grupos = telegram_setup.detectar(s, token, http=request.app.state.telegram_http)
    if not grupos:
        return _("Nenhum grupo ainda: mande /start no grupo onde o bot está e detecte de novo.")
    return ngettext("Grupo encontrado.", "%(num)s grupos encontrados.", len(grupos))


def _testar_chat(request: Request, token: str, chat: str) -> RedirectResponse:
    if not chat:
        return _erro("telegram", _("Erro: escolha o grupo antes de testar."))
    send_fn = request.app.state.send_test_fn or send_test
    ok, detalhe = send_fn(token, chat)
    modelo = _("Teste OK: %(detalhe)s") if ok else _("Teste falhou: %(detalhe)s")
    return _redirect(_url("telegram"), modelo % {"detalhe": detalhe}, erro=not ok)


@router.post("/setup/telegram")
def salvar_telegram_do_assistente(
    request: Request,
    acao: str = Form("salvar"),
    telegram_token: str = Form(""),
    chat_id: str = Form(""),
    chat_id_manual: str = Form(""),
    error_chat_id: str = Form(""),
):
    digitado = telegram_token.strip()
    if digitado and not telegram_setup.formato_de_token(digitado):
        return _erro("telegram", _("Erro: isso não parece um token do @BotFather."))
    chat = chat_id_manual.strip() or chat_id.strip()
    try:
        token = _guardar_token(request, digitado)
        if not token:
            return _erro("telegram", _("Erro: cole o token do bot ou clique em Pular."))
        if acao == "testar_token":
            return _redirect(_url("telegram"), _testar_token(request, token))
        if acao == "detectar":
            return _redirect(_url("telegram"), _detectar(request, token))
        if acao == "testar_chat":
            return _testar_chat(request, token, chat)
    except telegram_setup.ErroTelegram as exc:
        return _erro("telegram", _("Erro: %(erro)s", erro=exc))
    if not chat:
        return _erro("telegram", _("Erro: escolha o grupo ou clique em Pular."))
    with _sf(request)() as s:
        set_settings(s, {"telegram_chat_id": chat, "error_chat_id": error_chat_id or chat})
    return _seguir(request, "telegram")


@router.post("/setup/busca")
def salvar_busca_do_assistente(
    request: Request,
    acao: str = Form("criar"),
    url: str = Form(""),
    name: str = Form(""),
    profile_key: str = Form(""),
    teto_eur: str = Form(""),
):
    nova = NovaBusca(
        name=name,
        url=url,
        profile_key=profile_key,
        teto_eur=teto_eur,
        bloquear_vendedor_suspeito=True,
    )
    preenchido = {"url": url, "name": name, "profile_key": profile_key, "teto_eur": teto_eur}
    if acao == "criar":
        criacao = criar_busca(request, nova)
        if criacao.ok:
            return _seguir(request, "busca", criacao.msg)
        return _tela(request, "busca", erro=criacao.msg, busca=preenchido)
    sem_cidade = {"centro_lat": None, "centro_lon": None}
    try:
        lida = interpretar_da_request(request, url, sem_cidade)
        if not nova.profile_key:
            nova.profile_key = detectar_perfil(
                lida.params.get("keywords", ""), lida.params.get("category_id", "")
            )
            preenchido["profile_key"] = nova.profile_key
        if erro := erro_antes_da_previa(nova):
            return _tela(request, "busca", erro=erro, busca=preenchido)
        teto = _teto_do_form(teto_eur) if teto_eur.strip() else lida.teto_sugerido
        _params, anuncios = previa_da_url(request, url, sem_cidade)
    except (ValueError, WallapopError) as exc:
        return _tela(request, "busca", erro=_("Erro: %(erro)s", erro=exc), busca=preenchido)
    uteis, escondidos = sem_lixo_na_previa(anuncios, teto)
    previa = {"total": len(anuncios), "escondidos": escondidos, "itens": uteis[:AMOSTRA]}
    return _tela(request, "busca", previa=previa, busca=preenchido)
