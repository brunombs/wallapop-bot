"""Panel translations: gettext catalogs and the language of the current request.

The source texts are in Portuguese. The language is set per panel request and,
for Telegram messages, with `assistente.no_idioma_do_dono`; anywhere else (logs)
the source text comes out.
"""

from __future__ import annotations

import gettext as _gettext
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime
from functools import cache
from pathlib import Path

PASTA = Path(__file__).parent / "locale"
FONTE = "pt-BR"
# Panel language of an instance that has not chosen one.
PADRAO = "es"

_idioma: ContextVar[str] = ContextVar("idioma", default=FONTE)

# (short date and time, full date and time); the others use day/month.
_DATAS = {"en": ("%d %b %H:%M", "%d %b %Y %H:%M")}
_DATAS_PADRAO = ("%d/%m %H:%M", "%d/%m/%Y %H:%M")


@cache
def _catalogo(idioma: str) -> _gettext.NullTranslations:
    locale = idioma.replace("-", "_")
    return _gettext.translation("messages", PASTA, languages=[locale], fallback=True)


def idioma_atual() -> str:
    return _idioma.get()


def definir(idioma: str) -> None:
    _idioma.set(idioma)


@contextmanager
def usando(idioma: str) -> Iterator[None]:
    anterior = _idioma.set(idioma)
    try:
        yield
    finally:
        _idioma.reset(anterior)


def _(mensagem: str, /, **valores) -> str:
    """The message in the current language, filled with `%(name)s` values."""
    texto = _catalogo(_idioma.get()).gettext(mensagem) if mensagem else mensagem
    return texto % valores if valores else texto


def ngettext(singular: str, plural: str, num: int, /, **valores) -> str:
    """Plural aware `_`; `%(num)s` is always available."""
    texto = _catalogo(_idioma.get()).ngettext(singular, plural, num)
    return texto % {"num": num, **valores}


def formas(singular: str, plural: str) -> tuple[str, str]:
    """Both translated forms, still unfilled, for the panel script."""
    catalogo = _catalogo(_idioma.get())
    return catalogo.ngettext(singular, plural, 1), catalogo.ngettext(singular, plural, 2)


def N_(mensagem: str) -> str:
    """Mark a text for extraction; translate it later with `_`."""
    return mensagem


def lista(itens: list[str]) -> str:
    """'a, b and c' in the current language."""
    if len(itens) < 2:
        return "".join(itens)
    return _("%(inicio)s e %(fim)s", inicio=", ".join(itens[:-1]), fim=itens[-1])


def decimal(valor: float, casas: int = 1) -> str:
    texto = f"{valor:.{casas}f}"
    return texto if _idioma.get() == "en" else texto.replace(".", ",")


def inteiro(valor: int) -> str:
    """An integer with the thousands separator of the current language."""
    texto = f"{valor:,}"
    return texto if _idioma.get() == "en" else texto.replace(",", ".")


def data_dia(quando: datetime) -> str:
    return quando.strftime("%d %b %Y" if _idioma.get() == "en" else "%d/%m/%Y")


def data_curta(quando: datetime) -> str:
    return quando.strftime(_DATAS.get(_idioma.get(), _DATAS_PADRAO)[0])


def data_longa(quando: datetime) -> str:
    return quando.strftime(_DATAS.get(_idioma.get(), _DATAS_PADRAO)[1])
