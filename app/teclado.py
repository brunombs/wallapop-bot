"""Detects a MacBook listing that declares a broken keyboard, trackpad or Touch ID.

These parts are bonded to the chassis or logic board, so the repair is costly.
Loose keys, wear and battery wear still pass.
"""

from __future__ import annotations

import re

from app.aparelho import _negado

_FRASES = re.compile(r"[.!?;,()\n\r•|*]+|\s[-–—]\s|✅|⚠️|❌|📌")

_PECA = (
    r"(?:teclado|teclas?|letras?|trackpad|touch\s*pad|panel\s+t[áa]ctil"
    r"|click|clic|touch\s*id|lector\s+de\s+huellas?|sensor\s+de\s+huellas?)"
)
_FALHA = (
    r"(?:no\s+(?:le\s+)?(?:funcionan?|van?|responden?|hacen?|lee|reconoce|detecta|se\s+escucha)"
    r"|fallan?\b|fallo\b|falla\s+de|estropead|averiad|\brot[oa]s?\b"
    r"|da[ñn]ad|hundid|pegad[oa]s?\b|se\s+quedan?\s+pegad|repite)"
)
_ASPA = r"[\"“”'«»]?"

_REGRAS = tuple(
    re.compile(p)
    for p in (
        rf"{_PECA}{_ASPA}(?:(?!\bpero\b|\baunque\b|\bsalvo\b)[^\n]){{0,35}}?{_FALHA}",
        rf"{_FALHA}\s+(?:el|la|las|los|algunas|algunos|una|un|del)?\s*{_ASPA}{_PECA}",
    )
)
_ALVO_FALHA = re.compile(_FALHA)
# A foreign layout missing the "ñ" key is not a fault.
_LAYOUT = re.compile(r"letra\s+(?:la\s+)?ñ|tecla\s+(?:de\s+)?(?:la\s+)?ñ|otro\s+pa[íi]s")


def falha_de_teclado(*textos: str | None) -> str | None:
    """Return the sentence declaring the fault, or None."""
    for texto in textos:
        texto = (texto or "").lower()
        for frase in _FRASES.split(texto):
            if _LAYOUT.search(frase):
                continue
            for regra in _REGRAS:
                for achado in regra.finditer(frase):
                    falha = _ALVO_FALHA.search(frase, achado.start(), achado.end())
                    inicio = falha.start() if falha else achado.start()
                    # "no funciona" carries its own "no"; only a negation
                    # before it counts ("sin que falle").
                    if not _negado(frase, inicio):
                        return " ".join(frase.split())
    return None
