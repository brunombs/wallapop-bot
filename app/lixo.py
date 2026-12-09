"""O anuncio nao e uma venda que interesse: pecas, conserto, foto ou procura.

Entrou no lugar do juiz premium (11/2026), que vetava cerca de 2% do que lia.
Regra do dono: um pouco de lixo no Telegram e aceitavel, calar anuncio bom nao.
Por isso a lista e curta, so com frases sem leitura dupla. Cada padrao foi
conferido contra os 4.272 anuncios que o juiz tinha lido: o que casou entre os
aprovados por ele tambem era venda para pecas ou conserto. Defeito que se
conserta (camera, traseira, bateria) continua passando.

Vale para o titulo e a descricao INTEIRA, em qualquer perfil. Complementa a
`grave_defect_rx` dos perfis, que ja zera a nota de "no enciende" e afins.

Modulo PURO: o portao depende dele.
"""
from __future__ import annotations

import re

_PECAS = (
    r"\bpara\s+(?:piezas|repuestos?|despiece)\b"
    # "libre de golpes o piezas cambiadas" e elogio
    r"|\b(?:solo|como)\s+piezas\b(?!\s+(?:cambiad|original|nuev))"
    r"|\bpara\s+reparar\s+o\s+(?:para\s+)?piezas\b"
    # "para reparar" solto nao serve: "ideal para reparar la tapa"
    r"|\b(?:se\s+vende|vendo|l[oa]\s+vendo)\s+para\s+(?:reparar|reparaci[óo]n)"
    r"|\bno\s+llega\s+a\s+(?:arrancar|encender)\b"
)

_SO_FOTO = (
    r"\b(?:foto|imagen|imagem)\s+(?:impresa|imprimida|impressa)\b"
    r"|\bes\s+una\s+foto\b"
    r"|\bimpresi[óo]n\s+en\s+papel\b|\btodo\s+en\s+un\s+papel\b"
    r"|\bcaja\s+vac[íi]a\b"
)

# Quem escreve quer COMPRAR. So no comeco de uma frase, e "busco cambio" e
# vendedor aceitando troca.
_PROCURA = (
    r"(?:\A|[.!?]\s+|\n\s*)(?:compro|busco|se\s+busca|se\s+compra)\b"
    r"(?!\s+(?:cambi|comprador|interesad|vender))"
)

_REGRAS = (
    ("vendido para pecas ou conserto", re.compile(_PECAS)),
    ("so a foto ou a caixa", re.compile(_SO_FOTO)),
    ("anuncio de quem quer comprar", re.compile(_PROCURA)),
)

# "Cambio o vendo ... busco ps5": venda que aceita troca, o "busco" e o que o
# vendedor quer em troca (10/12/2026).
_VENDE_OU_TROCA = re.compile(
    r"\b(?:cambio\s+o\s+vendo|vendo\s+o\s+cambio|vendo\s*/\s*cambio"
    r"|cambio\s*/\s*vendo|acepto\s+cambios?)\b")

# So no TITULO (06/12/2026): o titulo e o resumo do vendedor, e "para reparar"
# ou "averiado" ali e o estado do aparelho, nao um detalhe ("ideal para reparar
# la tapa" na descricao continua passando).
_TITULO_ESTRAGADO = re.compile(
    r"\bpara\s+(?:reparar|arreglar)\b|\baveriad[oa]s?\b|\bda[ñn]ad[oa]s?\b"
    # O plural vale igual: e como se escreve de um par de oculos ("Ray-Ban Meta
    # Gen2 Wayfarer no funcionan", avisado em 30/11/2026).
    r"|\bno\s+(?:funcionan?|encienden?|cargan?|va)\b")

# "caja dañada", "funda algo dañada": o estrago e do acessorio, nao do
# aparelho (09/12/2026). So vale colado, sem virgula no meio: "dañado, con caja"
# continua sendo o aparelho.
_ACESSORIO_ANTES = re.compile(
    r"\b(?:caja|funda|cargador|cable|correa|estuche|protector)\b[^,.;:!?()\n]{0,15}$")

# Replica, imitacao ou clone, so no TITULO (06/12/2026): na descricao "copia
# de la factura" e documento, e "no es copia" e elogio.
_TITULO_REPLICA = re.compile(
    r"\b(?:r[ée]plica|imitaci[óo]n|clon(?:e|ico)?|copia|fake)\b")

# "No es para piezas", "sin caja vacia": a negacao logo antes inverte a frase.
_NEGACAO = re.compile(r"\b(?:no|ni|nunca|sin|jam[áa]s|nada)\b[^.,;!?\n]{0,20}$")


def motivo_de_lixo(titulo: str | None, descricao: str | None) -> str | None:
    """Por que este anuncio nao interessa, ou None."""
    titulo_min = (titulo or "").lower()
    for achado in _TITULO_ESTRAGADO.finditer(titulo_min):
        antes = titulo_min[max(0, achado.start() - 25):achado.start()]
        if _ACESSORIO_ANTES.search(
                titulo_min[max(0, achado.start() - 30):achado.start()]):
            continue
        if not _NEGACAO.search(antes):
            return "titulo diz que esta estragado"
    for achado in _TITULO_REPLICA.finditer(titulo_min):
        antes = titulo_min[max(0, achado.start() - 25):achado.start()]
        if not _NEGACAO.search(antes):
            return "replica ou imitacao"
    vende = bool(_VENDE_OU_TROCA.search(
        titulo_min + "\n" + (descricao or "").lower()))
    for texto in (titulo, descricao):
        texto = (texto or "").lower()
        for motivo, regra in _REGRAS:
            if vende and motivo == "anuncio de quem quer comprar":
                continue
            for achado in regra.finditer(texto):
                antes = texto[max(0, achado.start() - 25):achado.start()]
                if not _NEGACAO.search(antes):
                    return motivo
    return None
