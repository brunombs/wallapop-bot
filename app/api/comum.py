"""Helpers shared by the panel routes: templates, session, forms and AI pool."""

from __future__ import annotations

import logging
from pathlib import Path
from urllib.parse import quote

from fastapi import Request
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from jinja2 import pass_context
from markupsafe import Markup

from app import assistente
from app.api.glossario import dica, ha
from app.api.menu import resumo_do_menu
from app.api.seguranca import CAMPO, token_csrf
from app.models import ProviderState
from app.preferencias import CONJUNTOS

log = logging.getLogger(__name__)

templates = Jinja2Templates(directory=str(Path(__file__).parent / "templates"))


def _configuracao_incompleta(request: Request) -> list[tuple[str, str]]:
    """Missing setup steps, for the line at the top of every page."""
    try:
        with request.app.state.sf() as s:
            return assistente.faltando(s, request.app.state.cfg)
    except Exception:
        log.exception("painel: nao consegui ler a configuracao")
        return []


templates.env.globals["configuracao_incompleta"] = _configuracao_incompleta
templates.env.globals["dica"] = dica
templates.env.globals["menu"] = resumo_do_menu
templates.env.globals["conjuntos_de_regras"] = CONJUNTOS
templates.env.filters["ha"] = ha


@pass_context
def _campo_csrf(context) -> Markup:
    token = token_csrf(context["request"])
    return Markup('<input type="hidden" name="{}" value="{}">').format(CAMPO, token)


templates.env.globals["csrf"] = _campo_csrf
templates.env.globals["token_csrf"] = token_csrf


def _mil(n) -> str:
    """Short count: 950, 12,3 mil, 1,2 mi."""
    n = int(n or 0)
    if n < 1000:
        return str(n)
    if n < 1_000_000:
        return f"{n / 1000:.1f} mil".replace(".", ",")
    return f"{n / 1_000_000:.1f} mi".replace(".", ",")


templates.env.filters["mil"] = _mil


# Label for each source returned by `app.config_dinamica.origens`.
ROTULOS_ORIGEM = {
    "painel": "salvo aqui",
    "env": "vem do .env",
    "padrao": "padrao do codigo",
    None: "nao definido",
}


def mascarar(valor: str) -> str:
    """What the panel shows of a saved secret: its end, never the whole value."""
    valor = (valor or "").strip()
    if not valor:
        return ""
    return "…" + valor[-4:] if len(valor) >= 12 else "…"


def _sf(request: Request):
    return request.app.state.sf


def _redirect(url: str, msg: str) -> RedirectResponse:
    return RedirectResponse(f"{url}?msg={quote(msg)}", status_code=303)


def quer_json(request: Request) -> bool:
    return "application/json" in request.headers.get("accept", "")


def _responder(
    request: Request,
    url: str,
    msg: str,
    *,
    ok: bool = True,
    busca: dict | None = None,
    status: int | None = None,
):
    """Redirect for plain forms, or `{"ok", "msg", "busca"}` JSON for the panel JS.

    `busca` is the row summary so the JS can update the page without reloading.
    """
    if not quer_json(request):
        return _redirect(url, msg)
    return JSONResponse(
        {"ok": ok, "msg": msg, "busca": busca}, status_code=status or (200 if ok else 400)
    )


def _cotas_das_cadeias(session, cfg) -> tuple[list[dict], str | None]:
    """Today's usage for the models in the current chains only.

    Reads the effective config instead of the worker pool, which is rebuilt
    only on the next cycle. Returns (rows, error); error is an invalid chain
    stored in the database.
    """
    from app.ai.providers import ProviderPool, dia_da_cota, uso_de_ia_hoje

    pool = ProviderPool(cfg, None)
    try:
        cadeias = (("analise", pool.chain_analyze),)
    except ValueError as exc:
        return [], str(exc)
    linhas: dict[str, dict] = {}
    for rotulo, chain in cadeias:
        for spec in chain:
            linha = linhas.setdefault(
                spec.name,
                {
                    "model": spec.name,
                    "provider": spec.provider,
                    "rpd": spec.rpd,
                    "interval_s": spec.interval_s,
                    "pensamento": spec.pensamento,
                    "cadeias": [],
                    "dia": dia_da_cota(spec.provider),
                    "used": 0,
                },
            )
            if rotulo not in linha["cadeias"]:
                linha["cadeias"].append(rotulo)
    uso = uso_de_ia_hoje(session, {nome: linha["provider"] for nome, linha in linhas.items()})
    for linha in linhas.values():
        state = session.get(ProviderState, linha["model"])
        if state is not None and state.day == linha["dia"]:
            linha["used"] = state.used
        linha["uso"] = uso.get(linha["model"])
    return list(linhas.values()), None


async def _formulario(request: Request) -> dict[str, str]:
    """The whole POST body as a dict of strings."""
    form = await request.form()
    return {
        chave: valor for chave, valor in form.items() if isinstance(valor, str) and chave != CAMPO
    }


def _numero(
    bruto: str, conversor, rotulo: str, minimo: float | None = None, maximo: float | None = None
) -> None:
    """Raise ValueError unless the text parses as a number within range."""
    try:
        valor = conversor(bruto)
    except (TypeError, ValueError):
        raise ValueError(f"{rotulo} precisa ser um numero ('{bruto}' nao e)") from None
    fora = (minimo is not None and valor < minimo) or (maximo is not None and valor > maximo)
    if fora:
        raise ValueError(f"{rotulo} precisa estar entre {minimo} e {maximo}")
