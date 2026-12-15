"""Listings that are not a useful sale: parts, repair, photo only, or wanted ads.

Some noise in alerts is acceptable, silencing a good listing is not, so only
unambiguous phrases are listed. Fixable defects (camera, back, battery) pass.
Applies to title and description on every profile; complements each profile's
`grave_defect_rx`. Pure module.
"""

from __future__ import annotations

import re

from app.golpe import contato_externo, idioma_estrangeiro
from app.teclado import falha_de_teclado
from app.tela import PERFIS_COM_TELA, problema_de_tela

_PECAS = (
    r"\bpara\s+(?:piezas|repuestos?|despiece)\b"
    # "libre de golpes o piezas cambiadas" is praise
    r"|\b(?:solo|como)\s+piezas\b(?!\s+(?:cambiad|original|nuev))"
    r"|\bpara\s+reparar\s+o\s+(?:para\s+)?piezas\b"
    # A bare "para reparar" is not enough: "ideal para reparar la tapa"
    r"|\b(?:se\s+vende|vendo|l[oa]\s+vendo)\s+para\s+(?:reparar|reparaci[óo]n)"
    r"|\bno\s+llega\s+a\s+(?:arrancar|encender)\b"
)

_SO_FOTO = (
    r"\b(?:foto|imagen|imagem)\s+(?:impresa|imprimida|impressa)\b"
    r"|\bes\s+una\s+foto\b"
    r"|\bimpresi[óo]n\s+en\s+papel\b|\btodo\s+en\s+un\s+papel\b"
    r"|\bcaja\s+vac[íi]a\b"
)

# The poster wants to buy. Only at the start of a sentence; "busco cambio" is
# a seller open to trades.
_PROCURA = (
    r"(?:\A|[.!?]\s+|\n\s*)(?:compro|busco|se\s+busca|se\s+compra)\b"
    r"(?!\s+(?:cambi|comprador|interesad|vender))"
)

_REGRAS = (
    ("vendido para pecas ou conserto", re.compile(_PECAS)),
    ("so a foto ou a caixa", re.compile(_SO_FOTO)),
    ("anuncio de quem quer comprar", re.compile(_PROCURA)),
)

# "Cambio o vendo ... busco ps5": a sale open to trades, not a wanted ad.
_VENDE_OU_TROCA = re.compile(
    r"\b(?:cambio\s+o\s+vendo|vendo\s+o\s+cambio|vendo\s*/\s*cambio"
    r"|cambio\s*/\s*vendo|acepto\s+cambios?)\b"
)

# Title only: there "para reparar" or "averiado" describes the whole device.
_TITULO_ESTRAGADO = re.compile(
    r"\bpara\s+(?:reparar|arreglar)\b|\baveriad[oa]s?\b|\bda[ñn]ad[oa]s?\b"
    # Plural forms cover glasses: "Ray-Ban Meta Gen2 Wayfarer no funcionan".
    r"|\bno\s+(?:funcionan?|encienden?|cargan?|va)\b"
)

# "caja dañada": the damage is to an accessory. Only when adjacent, so
# "dañado, con caja" still refers to the device.
_ACESSORIO_ANTES = re.compile(
    r"\b(?:caja|funda|cargador|cable|correa|estuche|protector)\b[^,.;:!?()\n]{0,15}$"
)

# Replicas, title only: in descriptions "copia de la factura" is a document.
_TITULO_REPLICA = re.compile(r"\b(?:r[ée]plica|imitaci[óo]n|clon(?:e|ico)?|copia|fake)\b")

# "No es para piezas": a negation right before flips the meaning.
_NEGACAO = re.compile(r"\b(?:no|ni|nunca|sin|jam[áa]s|nada)\b[^.,;!?\n]{0,20}$")


def motivo_de_lixo(titulo: str | None, descricao: str | None) -> str | None:
    """Reason the listing is not worth alerting, or None."""
    titulo_min = (titulo or "").lower()
    for achado in _TITULO_ESTRAGADO.finditer(titulo_min):
        antes = titulo_min[max(0, achado.start() - 25) : achado.start()]
        if _ACESSORIO_ANTES.search(titulo_min[max(0, achado.start() - 30) : achado.start()]):
            continue
        if not _NEGACAO.search(antes):
            return "titulo diz que esta estragado"
    for achado in _TITULO_REPLICA.finditer(titulo_min):
        antes = titulo_min[max(0, achado.start() - 25) : achado.start()]
        if not _NEGACAO.search(antes):
            return "replica ou imitacao"
    vende = bool(_VENDE_OU_TROCA.search(titulo_min + "\n" + (descricao or "").lower()))
    for texto in (titulo, descricao):
        texto = (texto or "").lower()
        for motivo, regra in _REGRAS:
            if vende and motivo == "anuncio de quem quer comprar":
                continue
            for achado in regra.finditer(texto):
                antes = texto[max(0, achado.start() - 25) : achado.start()]
                if not _NEGACAO.search(antes):
                    return motivo
    return None


def motivo_do_anuncio(
    titulo: str | None, descricao: str | None, perfil: str | None, defeitos=()
) -> str | None:
    """Why the listing itself is junk (text rules the gate applies), or None.

    Stored in `listings.lixo` so the listings page can filter in SQL. Price and
    seller signals are not here: they depend on the search or change over time.
    """
    motivo = motivo_de_lixo(titulo, descricao)
    if motivo:
        return motivo
    textos = (titulo, descricao, *defeitos)
    if perfil in PERFIS_COM_TELA and problema_de_tela(*textos):
        return "tela com problema"
    if perfil == "macbook" and falha_de_teclado(*textos):
        return "teclado com falha"
    if perfil != "veiculo":
        if contato_externo(titulo, descricao):
            return "contato fora da plataforma"
        if idioma_estrangeiro(titulo, descricao):
            return "outro idioma"
    return None
