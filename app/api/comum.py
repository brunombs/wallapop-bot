"""O que as telas dividem: templates, sessao, formulario e pool."""

from __future__ import annotations

from pathlib import Path
from urllib.parse import quote

from fastapi import Request
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.templating import Jinja2Templates

from app.api.glossario import dica, ha
from app.api.menu import resumo_do_menu
from app.models import ProviderState
from app.preferencias import CONJUNTOS

templates = Jinja2Templates(directory=str(Path(__file__).parent / "templates"))


# icone "?" com explicacao e "ha 3 min" disponiveis em todo template
templates.env.globals["dica"] = dica
# saude + contagem de Revisar do menu (cache de 15 s em app.state)
templates.env.globals["menu"] = resumo_do_menu
templates.env.globals["conjuntos_de_regras"] = CONJUNTOS
templates.env.filters["ha"] = ha


def _mil(n) -> str:
    """Contagem curta: 950, 12,3 mil, 1,2 mi (tokens no Status)."""
    n = int(n or 0)
    if n < 1000:
        return str(n)
    if n < 1_000_000:
        return f"{n / 1000:.1f} mil".replace(".", ",")
    return f"{n / 1_000_000:.1f} mi".replace(".", ",")


templates.env.filters["mil"] = _mil


# rotulo em pt-BR para cada procedencia que `app.config_dinamica.origens` devolve
ROTULOS_ORIGEM = {
    "painel": "salvo aqui",
    "env": "vem do .env",
    "padrao": "padrao do codigo",
    None: "nao definido",
}


def _sf(request: Request):
    return request.app.state.sf


def _redirect(url: str, msg: str) -> RedirectResponse:
    return RedirectResponse(f"{url}?msg={quote(msg)}", status_code=303)


def quer_json(request: Request) -> bool:
    """O cliente (o JS do painel) pediu JSON em vez de redirect?"""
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
    """Uma resposta para os dois clientes da mesma rota.

    Sem `Accept: application/json` e o redirect de sempre (formulario sem JS).
    Com ele, `{"ok", "msg", "busca"}`: 200 quando deu certo, 400 por padrao
    quando nao deu (a rota pode pedir outro status, ex.: 404). `busca` e o
    resumo da linha, para o JS atualizar a tela sem recarregar.
    """
    if not quer_json(request):
        return _redirect(url, msg)
    return JSONResponse(
        {"ok": ok, "msg": msg, "busca": busca}, status_code=status or (200 if ok else 400)
    )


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


def _cotas_das_cadeias(session, cfg) -> tuple[list[dict], str | None]:
    """Uso de hoje SO dos modelos das cadeias que valem agora.

    Le a config efetiva (banco por cima do .env), e nao o pool do worker: o
    worker so reconstroi o pool no ciclo seguinte, que pode demorar minutos, e
    a tabela continuava mostrando modelos que ninguem mais chama logo depois
    de o dono trocar a cadeia. Modelo que so sobrou em `provider_state` nunca
    aparece. Devolve (linhas, erro); erro e a cadeia torta gravada no banco.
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
        # o que as requisicoes gastas RENDERAM (ok x falha, com o motivo)
        linha["uso"] = uso.get(linha["model"])
    return list(linhas.values()), None


async def _formulario(request: Request) -> dict[str, str]:
    """O POST inteiro como dict de texto.

    Cada secao do /system tem o proprio formulario e o proprio Salvar. Campo
    ausente no POST e de outra secao: nunca vira "apague". Os `orig_<campo>`
    escondidos trazem o valor que a pagina mostrou ao abrir (ver `_intocado`).
    """
    form = await request.form()
    return {chave: valor for chave, valor in form.items() if isinstance(valor, str)}


def _numero(
    bruto: str, conversor, rotulo: str, minimo: float | None = None, maximo: float | None = None
) -> None:
    """Confere que o texto vira numero (e cabe na faixa), ou levanta ValueError.

    Sem isto, "abc" ia parar no banco: `config_efetiva` descartava com um
    warning que ninguem le, e a etiqueta do painel dizia "salvo aqui" sobre um
    valor que nao valia nada. No caso do centro era pior, porque latitude e
    texto: "abc" atravessava tudo e congelava nos `api_params` da busca.
    """
    try:
        valor = conversor(bruto)
    except (TypeError, ValueError):
        raise ValueError(f"{rotulo} precisa ser um numero ('{bruto}' nao e)") from None
    fora = (minimo is not None and valor < minimo) or (maximo is not None and valor > maximo)
    if fora:
        raise ValueError(f"{rotulo} precisa estar entre {minimo} e {maximo}")
