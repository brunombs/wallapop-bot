"""Detects a listing that declares a damaged or replaced front screen.

A cracked, faulty or replaced front screen never alerts. A broken back glass,
scratches, wear and screen protectors pass. Reads only the seller's text: the
profile's `pantalla_rota` flag assumes the worst side when the text says
"roto" without saying where, and would drop a broken back.
"""

from __future__ import annotations

import re

PERFIS_COM_TELA = frozenset({"iphone", "ipad", "watch", "macbook"})

# Commas split sentences too, except between digits ("camara del 0,5").
_FRASES = re.compile(
    r"(?:(?<!\d)[.,]|[.,](?!\d)|[!?;()\n\r•|*])+"
    r"|\s[-–—]\s|✅|⚠️|📱|📌"
)

_TELA = (
    r"(?:pantall?a|display|screen|ecr[ãa]|cristal\s+(?:frontal|delantero|superior"
    r"|de\s+delante))"
)

# Another part between the screen and the problem owns the problem.
_OUTRA_PECA = (
    r"traser|atr[áa]s|posterior|tapa|c[áa]mara|lente|bater[íi]a"
    r"|carcasa|chasis|marco|borde|protector|templado|l[áa]mina"
    r"|bot[óo]n|face|altavoz|micr[óo]fono|teclado|correa|caja|puerto"
    r"|trackpad|cargador|funda|\bpero\b|\baunque\b|\bsolo\b"
)
_VAO = rf"(?:(?!{_OUTRA_PECA})[^\n]){{0,45}}?"
_LISTA = (
    r"(?:\s+y\s+(?:la\s+)?(?:bater[íi]a|c[áa]mara|(?:tapa|parte)"
    r"(?:\s+trasera)?))*(?:\s+(?:delantera|frontal)\s+y\s+(?:la\s+)?"
    r"trasera)?"
)

_DANO = (
    r"(?:\brot[oa]s?\b|rotura|estropead|rajad|\braj(?:a|ita)s?\b|agrietad|grieta|estallad"
    r"|quebrad|fisura|\bpartid[oa]|trencad|da[ñn]ad|averiad|despegad|\bgolpe"
    r"|\bpicaz(?:o|os)\b|\bpicad[oa]s?\b"
    r"|l[íi]neas?\b|franja"
    r"|ra[yl]+a\s+(?:verde|rosa|blanca|vertical|horizontal)|manch(?:a|ita)"
    r"|\blunar(?:es|cito)?\b"
    r"|punt(?:o|ito)s?\s+(?:negr|oscur|muert|blanc)|p[íi]xel(?:es)?\s+"
    r"(?:muert|oscur|quemad|negr|blanc|verde|encendid|fij)|en\s+negro|parpade"
    r"|no\s+(?:va\b|funciona|responde|enciende|se\s+ve))"
)
_TROCA = (
    r"(?:(?:se\s+tiene\s+que|hay\s+que|para)\s+cambiar|cambiad|cambi[óée]\b|sustituid|reemplazad|reparad|compatib(?:le|ile)"
    r"(?!\s+(?:con|with)\s+(?:el\s+|la\s+)?(?:l[áa]piz|apple\s+pencil|pencil|stylus|surface|s[\s-]*pen))"
    r"|gen[ée]ric|incell|(?:hard|soft)[\s-]*(?:to[\s-]*)?o?led|de\s+copia"
    r"|no\s+(?:es\s+|son\s+)?(?:la\s+)?original"
    # iOS warning about a part Apple did not pair
    r"|no\s+reconocid|desconocid)"
)

# A sentence about the camera, case or box owns its pixel/stain.
_OUTRA_COISA = (
    r"c[áa]mara|objetivo|lente|funda|caja|carcasa|traser|atr[áa]s"
    r"|foto|imagen|zoom|bolso|piel"
)

_ARTIGO = r"(?:\s+(?:la|una|de|el|del))*\s+"

# Damage is never excused; a replacement is excused when Apple did it.
_REGRAS_DANO = tuple(
    re.compile(p)
    for p in (
        rf"{_TELA}{_LISTA}{_VAO}{_DANO}",
        # problem before screen: "grieta en la esquina de la pantalla"
        rf"(?:rot[oa]\b|rotura|grieta|fisura|\bgolpe|\bpicaz(?:o|os)\b|\bpicad[oa]s?\b"
        rf"|manch(?:a|ita)|\braj(?:a|ita)\b"
        rf"|\blunar(?:es|cito)?\b|l[íi]nea|franja"
        rf"|punt(?:o|ito)s?\s+(?:negr|oscur|muert|blanc)\w*|p[íi]xel(?:es)?\s+"
        rf"(?:muert|oscur|quemad|negr|blanc|verde|fij)\w*|da[ñn][oó]\b|da[ñn]ad[oa]\s+en)"
        # "perfecto" / "por lo demas" closes the list of defects
        rf"(?:(?!{_OUTRA_PECA}|\sy\s|\bperfect[oa]|por\s+lo\s+dem[áa]s"
        rf"|\bno\s+(?:est[áa]\s+en|es\s+(?:en|de))\b)"
        rf"[^\n]){{0,60}}?{_TELA}",
        # a spreading "raya" is a crack, not a scratch
        rf"(?:ra[yl]+as?|grietas?|l[íi]neas?)\s+(?:que\s+)?se\s+(?:han|ha|van|est[áa]n)"
        rf"\s+(?:extendid|extendiendo|expandid|abriendo)(?:(?!{_OUTRA_PECA})[^\n]){{0,40}}?"
        rf"{_TELA}",
        r"(?:sin|no\s+tiene|no\s+funciona\s+el)\s+true\s*tone",
        # unnamed "defecto en la pantalla"; cosmetic defects pass
        rf"\bdefectos?\s+(?!(?:\w+\s+)?(?:est[ée]tic|de\s+(?:ara[ñn]|ray|ral|rasg|uso)))"
        rf"(?:\w+\s+){{0,2}}?(?:en|de)\s+(?:la\s+)?{_TELA}",
        # a pixel mentioned as a finding is a screen defect even without "pantalla"
        rf"^(?!.*(?:{_OUTRA_COISA})).*?"
        r"\b(?:un|unos|algun[oa]?s?|peque[ñn][oa]s?|zona\s+de|varios|mancha\s+de)"
        r"\s+(?:peque[ñn][oa]s?\s+)?p[íi]xel(?:es)?\b",
        # same for spots, unless the sentence names another part
        rf"^(?!.*(?:{_OUTRA_COISA})).*?"
        rf"(?:salen|sale|aparece[n]?|tiene|hay|con)\s+(?:un|unos|una|unas)\s+"
        rf"(?:peque[ñn][oa]s?\s+)?(?:punt(?:o|ito)s?\s+(?:negr|oscur|muert|blanc)"
        rf"|manch(?:a|ita)s?\b)(?!(?:(?!\n).){{0,40}}?(?:{_OUTRA_PECA}))",
        r"t[áa]ctil\s+no\s+(?:funciona|va|responde)",
    )
)

_REGRAS_TROCA = tuple(
    re.compile(p)
    for p in (
        rf"{_TELA}{_LISTA}{_VAO}{_TROCA}(?!\w*\s+(?:la|el)\s+(?:{_OUTRA_PECA}))",
        rf"(?:(?:re)?cambio\s+de\s+|(?:cambi(?:ad[oa]|ar(?:le)?|[óée]|e)|sustituir"
        rf"|reemplazar|reparar){_ARTIGO}){_TELA}",
        # "cambié el chasis y la pantalla", but not "cambié la batería y la
        # pantalla está perfecta"
        rf"cambi(?:ad[oa]s?|ar(?:le)?|[óée]){_ARTIGO}(?:bater[íi]a|chasis|carcasa|marco|c[áa]mara"
        rf"|tapa(?:\s+trasera)?)\s+y\s+(?:la\s+)?{_TELA}\s*(?:$|(?:y|por|en|hace|pero|porque|todo)\b)",
        # "pantalla nueva" is a replaced part; "como nueva" is condition
        rf"{_TELA}\s+(?:es\s+|est[áa]\s+)?(?:nueva|nuov[oa]|reci[ée]n\s+(?:puesta|"
        rf"cambiada))",
    )
)

# A replacement done by Apple is an original part. Any hint of a non-original
# part or a pending repair cancels that excuse.
_FEITO_NA_APPLE = re.compile(
    r"\b(?:en|por)\s+(?:la\s+|el\s+|una\s+)?(?:apple(?:\s*store)?\b"
    r"|sat\s+(?:oficial|de\s+apple|autorizado)"
    r"|servicio\s+(?:t[ée]cnico\s+)?(?:oficial|autorizado|de\s+apple)"
    r"|tienda\s+(?:oficial\s+)?(?:de\s+)?apple|genius\s+bar)|\bapple\s*care\b"
)
_TROCA_SUSPEITA = re.compile(
    r"no\s+(?:es\s+|son\s+)?(?:la\s+)?original|gen[ée]ric|incell|compatib|de\s+copia"
    r"|no\s+reconocid|desconocid|o?led\s+(?:hard|soft)|(?:hard|soft)[\s-]*o?led|necesit|hay\s+que|tiene\s+que"
    r"|para\s+cambiar|cambiarle|ha\s+de\s+cambiar"
)

_PROTETOR = re.compile(
    rf"{_TELA}\s+protectora?\b|(?:protector(?:es)?|cristal(?:es)?\s+(?:templado|protector)|l[áa]mina"
    rf"|mica)(?:\s+(?:de|para))?(?:\s+(?:la|el))?\s*(?:{_TELA})?"
)
_CULPA_DO_PROTETOR = re.compile(
    r"\b(?:es|son|sobre)\s+(?:s[óo]lo\s+)?(?:en\s+)?(?:el|del)\s+"
    r"(?:protector|cristal\s+(?:templado|protector|de\s+protecci[óo]n))"
    r"|\bburbuja"
)
# A list comma ("pantalla, bateria y tapa") does not split sentences.
_VIRGULA_DE_LISTA = re.compile(
    rf"({_TELA}),(?=\s*(?:la\s+)?(?:bater[íi]a|c[áa]mara|tapa(?:\s+trasera)?"
    rf"|parte\s+trasera)\s+y\b)"
)
_TELA_TRASEIRA = re.compile(rf"{_TELA}\s+(?:traser[ao]|de\s+atr[áa]s)")

# A negation reaches only the next problem word: "no funciona debido a un
# golpe" negates "funciona", not "golpe".
_NEGACAO = re.compile(
    r"\b(?:sin|ni|no|nunca|tampoco|nada|ning[úu]n[ao]?|jam[áa]s|cero|sem|nem"
    r"|n[ãa]o)\b"
    r"(?:\s+(?!funciona|va\b)\w+){0,4}\s*$"
)
_ALVO = re.compile(
    rf"{_DANO}|{_TROCA}|(?:re)?cambi|sustitu|reemplaz|repar"
    r"|p[íi]xel|punt(?:o|ito)s?\b|manch|defecto"
)


def _negado(frase: str, achado: re.Match) -> bool:
    """True if a negation shortly precedes the last problem word in the match."""
    alvo = next(reversed(list(_ALVO.finditer(frase, achado.start(), achado.end()))), None)
    if alvo is None:
        return False
    antes = frase[max(0, alvo.start() - 25) : alvo.start()]
    return bool(_NEGACAO.search(antes))


# "se ve con la pantalla en negro" describes how to see a scratch, not a defect.
# "con la pantalla apagada se ven manchas" is still a defect.
_TELA_APAGADA = re.compile(
    rf"\bse\s+ve\s+(?:s[óo]lo\s+)?con\s+(?:la\s+|el\s+)?{_TELA}"
    r"\s+(?:encendida|apagada|en\s+negro)"
    rf"|\bcon\s+(?:la\s+|el\s+)?{_TELA}\s+(?:encendida|apagada|en\s+negro)"
    r"(?=\s+no\s+se\s+ven?\b(?!\s+(?:nada|la\s+imagen)))"
)


def _frases_limpas(texto: str | None):
    """Yield the sentences with back screen and protector mentions neutralized."""
    texto = _VIRGULA_DE_LISTA.sub(r"\1 y", (texto or "").lower())
    texto = _TELA_APAGADA.sub(" con luz ", texto)
    for frase in _FRASES.split(texto):
        if _CULPA_DO_PROTETOR.search(frase):
            continue
        frase = _TELA_TRASEIRA.sub(" trasera ", frase)
        yield _PROTETOR.sub(" protector ", frase)


def _achou(regras, frase: str) -> bool:
    return any(not _negado(frase, achado) for regra in regras for achado in regra.finditer(frase))


def problema_de_tela(*textos: str | None) -> str | None:
    """Return the sentence declaring the problem, or None."""
    # The title may say "cambiada" and the description "en Apple": one clean
    # Apple replacement excuses the others.
    apple_trocou = any(
        _achou(_REGRAS_TROCA, frase)
        and _FEITO_NA_APPLE.search(frase)
        and not _TROCA_SUSPEITA.search(frase)
        for texto in textos
        for frase in _frases_limpas(texto)
    )
    for texto in textos:
        for frase in _frases_limpas(texto):
            if _achou(_REGRAS_DANO, frase):
                return " ".join(frase.split())
            if _achou(_REGRAS_TROCA, frase) and not (
                not _TROCA_SUSPEITA.search(frase)
                and (_FEITO_NA_APPLE.search(frase) or apple_trocou)
            ):
                return " ".join(frase.split())
    return None
