"""What the new-search form fills in by itself from the typed text or URL."""

from __future__ import annotations

import json
import re

from sqlalchemy import select

from app.filtros_busca import MODELOS_POR_PERFIL
from app.i18n import _
from app.models import Search
from app.products import all_profiles
from app.wallapop.urlmap import params_for_sweep

# Words in the search that point at a product profile, in match order.
_PALAVRAS_DO_PERFIL = (
    ("iphone", ("iphone",)),
    ("macbook", ("macbook",)),
    ("ipad", ("ipad",)),
    ("watch", ("apple watch",)),
    ("rayban", ("ray ban", "ray-ban", "rayban")),
)
# The vehicles category of the site.
_CATEGORIA_VEICULO = "100"

_MARCAS = {
    "iphone": "iPhone",
    "ipad": "iPad",
    "ipod": "iPod",
    "imac": "iMac",
    "macbook": "MacBook",
    "airpods": "AirPods",
    "ps5": "PS5",
    "ps4": "PS4",
    "ray-ban": "Ray-Ban",
    "rayban": "Ray-Ban",
}
_TOKEN_CURTO = re.compile(r"^(?:[a-z]\d+|\d+[a-z]{1,2})$")
_TOKENS = re.compile(r"[^\W_]+")
_CURINGA_NUMERICO = re.compile(r"\[0-9\]\*$")


def nome_sugerido(palavras: str) -> str:
    """'iphone 13 pro' -> 'iPhone 13 Pro'."""
    partes = []
    for palavra in palavras.split():
        baixa = palavra.lower()
        if baixa in _MARCAS:
            partes.append(_MARCAS[baixa])
        elif _TOKEN_CURTO.match(baixa):
            partes.append(baixa.upper())
        else:
            partes.append(palavra[:1].upper() + palavra[1:].lower())
    return " ".join(partes)


def detectar_perfil(palavras: str, categoria: str = "") -> str:
    """Profile key suggested by the words or category; "" when none fits."""
    existentes = {p.key for p in all_profiles()}
    texto = palavras.lower()
    if categoria.split(",")[0].strip() == _CATEGORIA_VEICULO and "veiculo" in existentes:
        return "veiculo"
    for chave, termos in _PALAVRAS_DO_PERFIL:
        if chave in existentes and any(t in texto for t in termos):
            return chave
    return ""


def _tokens(texto: str) -> list[str]:
    return _TOKENS.findall(texto.lower())


def _tokens_do_rotulo(rotulo: str) -> list[str]:
    # "Air 5 (M1)": the chip says more than people type.
    return _tokens(re.sub(r"\(.*?\)", " ", rotulo))


def _contem(seq: list[str], parte: list[str]) -> bool:
    n = len(parte)
    return n > 0 and any(seq[i : i + n] == parte for i in range(len(seq) - n + 1))


def modelos_da_busca(perfil: str, palavras: str) -> tuple[list[str], list[str]]:
    """Model chips (patterns) the words name, and those the search brings.

    The site matches text, so "iphone 12 pro" also brings the 12 Pro Max: the first
    list is what to pre-select, the second is everything the results can contain.
    """
    chips = MODELOS_POR_PERFIL.get(perfil, ())
    k = _tokens(palavras)
    rotulos = [(padrao, _tokens_do_rotulo(rotulo)) for padrao, rotulo in chips]
    achados = [(p, t) for p, t in rotulos if _contem(k, t)]
    # Keep the most specific: "13" is implied by "13 Pro".
    marcar = [p for p, t in achados if not any(t != u and _contem(u, t) for _p2, u in achados)]
    # The longest slice of the words that opens some chip label.
    melhor: list[str] = []
    for i in range(len(k)):
        for j in range(len(k), i, -1):
            fatia = k[i:j]
            if len(fatia) > len(melhor) and any(t[: len(fatia)] == fatia for _p, t in rotulos):
                melhor = fatia
                break
    trazidos = [p for p, t in rotulos if melhor and t[: len(melhor)] == melhor]
    for padrao in marcar:
        if padrao not in trazidos:
            trazidos.append(padrao)
    return marcar, trazidos


def _como_botao(padrao: str) -> str:
    return _CURINGA_NUMERICO.sub("*", padrao.lower())


def variantes_fora_dos_botoes(perfil: str, variantes: str) -> list[str]:
    """Parts of a stored variants text that no model button writes."""
    dos_botoes = set()
    for padrao, _rotulo in MODELOS_POR_PERFIL.get(perfil, ()):
        dos_botoes |= {padrao.lower(), _como_botao(padrao)}
    partes = [p.strip() for p in re.split(r"[\n,]+", variantes or "") if p.strip()]
    return [p for p in partes if p.lower() not in dos_botoes]


def chave_de_coleta(params: dict[str, str]) -> str:
    """Same key for searches that collect the same listings."""
    coleta = params_for_sweep(params, incremental=False)
    if "keywords" in coleta:
        coleta["keywords"] = coleta["keywords"].lower()
    return json.dumps(coleta, sort_keys=True)


def buscar_duplicada(session, params: dict[str, str]) -> Search | None:
    """A live (active or paused) search that collects exactly the same listings."""
    chave = chave_de_coleta(params)
    for busca in session.execute(select(Search).where(Search.archived.is_(False))).scalars():
        try:
            existentes = json.loads(busca.api_params)
        except (TypeError, ValueError):
            continue
        if isinstance(existentes, dict) and chave_de_coleta(existentes) == chave:
            return busca
    return None


def aviso_de_preco(teto_sugerido: int | None) -> str:
    """One line about the price filter of a pasted URL, which the sweep ignores."""
    if teto_sugerido is None:
        return _(
            "O filtro de preço do endereço não vale na busca, para o preço de "
            "comparação não ficar distorcido."
        )
    return _(
        "O filtro de preço do endereço não vale na busca, para o preço de "
        "comparação não ficar distorcido. O máximo de %(valor)s € virou o teto sugerido.",
        valor=teto_sugerido,
    )
