"""O MacBook declara teclado, trackpad ou Touch ID com falha?

Regra do dono (06/12/2026), so para MacBook: teclado, trackpad (inclusive o
clique) ou Touch ID que nao funciona nao avisa. No MacBook o teclado e o
trackpad vem presos ao chassi e o Touch ID a placa: o conserto e caro ou nao
existe fora da Apple. Tecla com folga, tecla trocada e marca de uso passam.
Bateria NAO e trava (decisao do dono: so avisar).

Le so o texto do vendedor e os `defects` que a IA copiou dele. Modulo PURO:
o portao depende dele.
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
        # "teclado ... no funciona", "touch id no funciona", "algunas letras no funcionan"
        rf"{_PECA}{_ASPA}(?:(?!\bpero\b|\baunque\b|\bsalvo\b)[^\n]){{0,35}}?{_FALHA}",
        # "no funciona el click del touchpad", "falla la tecla de mayuscula"
        rf"{_FALHA}\s+(?:el|la|las|los|algunas|algunos|una|un|del)?\s*{_ASPA}{_PECA}",
    )
)
_ALVO_FALHA = re.compile(_FALHA)
# Teclado de outro pais sem a tecla "ñ" nao e falha, e layout (o dono aceita
# qualquer um): "al comprarlo en otro pais no le va la letra ñ".
_LAYOUT = re.compile(r"letra\s+(?:la\s+)?ñ|tecla\s+(?:de\s+)?(?:la\s+)?ñ|otro\s+pa[íi]s")


def falha_de_teclado(*textos: str | None) -> str | None:
    """Trecho que declara teclado, trackpad ou Touch ID com falha, ou None."""
    for texto in textos:
        texto = (texto or "").lower()
        for frase in _FRASES.split(texto):
            if _LAYOUT.search(frase):
                continue
            for regra in _REGRAS:
                for achado in regra.finditer(frase):
                    falha = _ALVO_FALHA.search(frase, achado.start(), achado.end())
                    inicio = falha.start() if falha else achado.start()
                    # "no funciona" ja traz o "no": a negacao que conta e a de
                    # ANTES dele ("sin que falle", "nunca ha fallado").
                    if not _negado(frase, inicio):
                        return " ".join(frase.split())
    return None
