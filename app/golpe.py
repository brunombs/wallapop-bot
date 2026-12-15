"""Scam text heuristics: off-platform contact and foreign-language templates.

Pure module: reads only seller text. Designed to complement account-age checks,
since scammers frequently reuse older compromised accounts.
"""

from __future__ import annotations

import re

from app.products.base import titulo_comparavel

# Matches phone-like digit runs (7 to 14 digits with spaces, dashes or dots),
# avoiding prices and storage numbers by requiring contact context nearby.
_TELEFONE = r"(?:\+?\d[\d\s.\-]{6,16}\d)"

_APP_MENSAGEM = r"(?:what\s*s?\s*a?p+p?|wasap|watsap|wsp|telegram)"

# Patterns run on accent-stripped lowercase text (`titulo_comparavel`).
# Off-platform contact: messaging app paired with a number, handle, or explicit
# contact verb. Casual mentions ("probado en WhatsApp", "uso solo whatsapp",
# "por whatsapp no contesto", "acepto bizum en mano") must pass.
_CONTATO_APP_NUMERO = re.compile(
    rf"\b{_APP_MENSAGEM}\b[^.\n]{{0,24}}{_TELEFONE}"
    rf"|{_TELEFONE}[^.\n]{{0,20}}\b{_APP_MENSAGEM}\b"
)
_CONTATO_APP_VERBO = re.compile(
    rf"\b(?:escrib\w*|habl\w*|contact\w*|llam\w*|envi(?:a|ame|ar|arme|en|o)\b"
    rf"|atiend\w*|atencion|manda\w*)\s+"
    rf"(?:me\s+)?(?:por|al|a|via)\s+\b{_APP_MENSAGEM}\b"
    rf"|\b{_APP_MENSAGEM}\s*[:/\-]\s*(?:@[\w.]+|\+?\d{{6,}})"
    r"|\bt\.me/[\w_]+"
)
_CONTATO_TEL_EXPLICITO = re.compile(
    rf"(?:\btlf\.?|\btelefono|\bllam(?:a|ar|ame|arme|en)\b"
    rf"|\bescrib(?:e|eme|ir|irme)\s+al\b|\bcontact(?:a|ar|ame|arme)\s+al\b)"
    rf"[^.\n]{{0,15}}{_TELEFONE}"
)
# "no dudes en llamarme" is an invitation, not a negation.
_NEGACAO_ANTES = re.compile(r"\b(?:no(?!\s+dudes?\b)|nunca|tampoco|ni)\b[^.,;!?\n]{0,20}$")

_REGRAS_CONTATO = (
    _CONTATO_APP_NUMERO,
    _CONTATO_APP_VERBO,
    _CONTATO_TEL_EXPLICITO,
)

# Distinct Italian markers common in cross-border scam templates on Wallapop ES.
# Requiring at least two avoids false positives from isolated words or typos.
_MARCADORES_ITALIANO = tuple(
    re.compile(p)
    for p in (
        r"\bspedizion[ei]\b|\bspedire\b",
        r"\b(?:scatola|scstola)\b",
        r"\bcaricabatterie\b",
        r"\bsenza\s+graff[io]\b|\bgraffio\b",
        r"\bgaranzia\b",
        r"\bpari\s+a\s+nuovo\b|\bcome\s+nuovo\b",
        r"\bbatteria\b",
        r"\bprezzo\b",
        r"\bcondizioni\s+(?:perfette|ottime|estetiche)\b|\bperfette\s+condizioni\b",
        r"\britiro\s+in\s+sede\b|\btutta\s+italia\b",
        r"\bmai\s+riparat[oa]\b",
        r"\bin\s+dotazione\b",
        r"\bdisponibili\b|\bal\s+negozio\b",
        r"\bcolore\b|\bbianco\b|\barancione\b",
        r"\bnon\s+funziona\b|\bdi\s+seguito\b",
    )
)
_MIN_MARCADORES_IDIOMA = 2


def contato_externo(*textos: str | None) -> str | None:
    """Return the matched off-platform contact snippet, or None."""
    for texto in textos:
        baixo = titulo_comparavel(texto)
        if not baixo:
            continue
        for regra in _REGRAS_CONTATO:
            for achado in regra.finditer(baixo):
                antes = baixo[max(0, achado.start() - 25) : achado.start()]
                if not _NEGACAO_ANTES.search(antes):
                    return " ".join(achado.group(0).split())
    return None


def idioma_estrangeiro(*textos: str | None) -> str | None:
    """Return the detected non-Spanish template language, or None."""
    junto = "\n".join(titulo_comparavel(t) for t in textos if t)
    if not junto:
        return None
    pontos = sum(1 for rx in _MARCADORES_ITALIANO if rx.search(junto))
    if pontos >= _MIN_MARCADORES_IDIOMA:
        return "it"
    return None
