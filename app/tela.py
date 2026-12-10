"""O anuncio declara problema ou troca na TELA da frente?

Regra do dono (28/11/2026): tela trincada, com defeito ou ja substituida nao
interessa, nem para avisar. Vidro traseiro quebrado ou trocado pode interessar,
e quem nao menciona a tela passa. Arranhao e marca de uso tambem passam, e
protetor de tela nao e tela.

Le so o que o vendedor escreveu. A flag `pantalla_rota` do perfil nao serve
aqui: ela assume o pior lado quando o texto diz "roto" sem dizer onde, e
descartaria justamente a traseira quebrada.

Modulo PURO: o portao depende dele.
"""

from __future__ import annotations

import re

# Perfis cujo produto tem tela que o dono quer original.
PERFIS_COM_TELA = frozenset({"iphone", "ipad", "watch", "macbook"})

# Fim de frase. Virgula tambem separa: "pantalla perfecta, bateria cambiada".
# Ponto e virgula entre digitos nao: "la camara del 0,5 tiene una manchita".
_FRASES = re.compile(
    r"(?:(?<!\d)[.,]|[.,](?!\d)|[!?;()\n\r•|*])+"
    r"|\s[-–—]\s|✅|⚠️|📱|📌"
)

_TELA = (
    r"(?:pantall?a|display|screen|ecr[ãa]|cristal\s+(?:frontal|delantero|superior"
    r"|de\s+delante))"
)

# Outra peca (ou o protetor) entre a tela e o problema: o problema e dela.
_OUTRA_PECA = (
    r"traser|atr[áa]s|posterior|tapa|c[áa]mara|lente|bater[íi]a"
    r"|carcasa|chasis|marco|borde|protector|templado|l[áa]mina"
    r"|bot[óo]n|face|altavoz|micr[óo]fono|teclado|correa|caja|puerto"
    r"|trackpad|cargador|funda|\bpero\b|\baunque\b|\bsolo\b"
)
_VAO = rf"(?:(?!{_OUTRA_PECA})[^\n]){{0,45}}?"
# "pantalla, bateria y tapa" chega aqui ja cortado na virgula; o "y" nao corta.
_LISTA = (
    r"(?:\s+y\s+(?:la\s+)?(?:bater[íi]a|c[áa]mara|(?:tapa|parte)"
    r"(?:\s+trasera)?))*(?:\s+(?:delantera|frontal)\s+y\s+(?:la\s+)?"
    r"trasera)?"
)

_DANO = (
    r"(?:\brot[oa]s?\b|rotura|estropead|rajad|\braj(?:a|ita)s?\b|agrietad|grieta|estallad"
    r"|quebrad|fisura|\bpartid[oa]|trencad|da[ñn]ad|averiad|despegad|\bgolpe"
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
    r"|no\s+(?:es\s+|son\s+)?(?:la\s+)?original)"
)

# Frase que fala de camera, capa ou caixa: o pixel/mancha e dela, nao da tela.
_OUTRA_COISA = (
    r"c[áa]mara|objetivo|lente|funda|caja|carcasa|traser|atr[áa]s"
    r"|foto|imagen|zoom|bolso|piel"
)

_ARTIGO = r"(?:\s+(?:la|una|de|el|del))*\s+"

# Duas familias de regra (09/12/2026): DANO (rota, mancha, pixel...) nunca e
# desculpado; TROCA (cambiada, nueva...) e desculpada quando foi feita na Apple.
_REGRAS_DANO = tuple(
    re.compile(p)
    for p in (
        # "pantalla ... rota"
        rf"{_TELA}{_LISTA}{_VAO}{_DANO}",
        # "grieta en la esquina de la pantalla"
        rf"(?:rot[oa]\b|rotura|grieta|fisura|\bgolpe|manch(?:a|ita)|\braj(?:a|ita)\b"
        rf"|\blunar(?:es|cito)?\b|l[íi]nea|franja"
        rf"|punt(?:o|ito)s?\s+(?:negr|oscur|muert|blanc)\w*|p[íi]xel(?:es)?\s+"
        rf"(?:muert|oscur|quemad|negr|blanc|verde|fij)\w*|da[ñn][oó]\b|da[ñn]ad[oa]\s+en)"
        # "la raja no esta en la pantalla" diz o contrario
        # "golpe ... por lo demas perfecto pantalla perfecta" (10/12/2026): o
        # golpe nao tem lugar dito, e "perfecto" ja fechou a lista de defeitos
        rf"(?:(?!{_OUTRA_PECA}|\sy\s|\bperfect[oa]|por\s+lo\s+dem[áa]s"
        rf"|\bno\s+(?:est[áa]\s+en|es\s+(?:en|de))\b)"
        rf"[^\n]){{0,60}}?{_TELA}",
        # "un golpe ... las rayas se han extendido hacia arriba en la pantalla"
        # (07/12/2026): raya que se espalha e trinca, nao arranhao
        rf"(?:ra[yl]+as?|grietas?|l[íi]neas?)\s+(?:que\s+)?se\s+(?:han|ha|van|est[áa]n)"
        rf"\s+(?:extendid|extendiendo|expandid|abriendo)(?:(?!{_OUTRA_PECA})[^\n]){{0,40}}?"
        rf"{_TELA}",
        r"(?:sin|no\s+tiene|no\s+funciona\s+el)\s+true\s*tone",
        # "pequeno defecto en la pantalla" (06/12/2026): defeito sem nome, mas na
        # tela. So na ordem defeito -> tela: "pantalla perfecta, el unico defecto
        # es la bateria" fala de outra peca.
        # "defectos esteticos" e "defectos de aranazos" sao marca de uso: passam.
        rf"\bdefectos?\s+(?!(?:\w+\s+)?(?:est[ée]tic|de\s+(?:ara[ñn]|ray|ral|rasg|uso)))"
        rf"(?:\w+\s+){{0,2}}?(?:en|de)\s+(?:la\s+)?{_TELA}",
        # "tiene un pequeno pixel al lado izquierdo", "zona de pixeles negros":
        # pixel citado como achado e defeito de tela, mesmo sem a palavra tela
        rf"^(?!.*(?:{_OUTRA_COISA})).*?"
        r"\b(?:un|unos|algun[oa]?s?|peque[ñn][oa]s?|zona\s+de|varios|mancha\s+de)"
        r"\s+(?:peque[ñn][oa]s?\s+)?p[íi]xel(?:es)?\b",
        # "en la esquina salen unos puntos blancos": idem, salvo se a frase diz
        # de que outra peca e (camara, funda...)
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
        # "pantalla ... cambiada"; "cambiada la bateria" fala de outra peca
        rf"{_TELA}{_LISTA}{_VAO}{_TROCA}(?!\w*\s+(?:la|el)\s+(?:{_OUTRA_PECA}))",
        # "cambio de pantalla", "le cambie la pantalla", "hay que cambiarle la..."
        rf"(?:(?:re)?cambio\s+de\s+|(?:cambi(?:ad[oa]|ar(?:le)?|[óée]|e)|sustituir"
        rf"|reemplazar|reparar){_ARTIGO}){_TELA}",
        # "pantalla nueva" e peca trocada; "pantalla como nueva" e conservacao
        rf"{_TELA}\s+(?:es\s+|est[áa]\s+)?(?:nueva|nuov[oa]|reci[ée]n\s+(?:puesta|"
        rf"cambiada))",
    )
)

# Troca feita pela propria Apple (loja, SAT oficial, AppleCare) e peca original:
# nao cala. Qualquer sinal de peca nao original ou de troca ainda por fazer
# anula a desculpa ("na duvida, nao calar" nao vale quando o texto ja confessa).
_FEITO_NA_APPLE = re.compile(
    r"\b(?:en|por)\s+(?:la\s+|el\s+|una\s+)?(?:apple(?:\s*store)?\b"
    r"|sat\s+(?:oficial|de\s+apple|autorizado)"
    r"|servicio\s+(?:t[ée]cnico\s+)?(?:oficial|autorizado|de\s+apple)"
    r"|tienda\s+(?:oficial\s+)?(?:de\s+)?apple|genius\s+bar)|\bapple\s*care\b"
)
_TROCA_SUSPEITA = re.compile(
    r"no\s+(?:es\s+|son\s+)?(?:la\s+)?original|gen[ée]ric|incell|compatib|de\s+copia"
    r"|o?led\s+(?:hard|soft)|(?:hard|soft)[\s-]*o?led|necesit|hay\s+que|tiene\s+que"
    r"|para\s+cambiar|cambiarle|ha\s+de\s+cambiar"
)

# Protetor de tela sai do texto antes de procurar a tela.
_PROTETOR = re.compile(
    rf"{_TELA}\s+protectora?\b|(?:protector(?:es)?|cristal(?:es)?\s+(?:templado|protector)|l[áa]mina"
    rf"|mica)(?:\s+(?:de|para))?(?:\s+(?:la|el))?\s*(?:{_TELA})?"
)
_CULPA_DO_PROTETOR = re.compile(
    r"\b(?:es|son|sobre)\s+(?:s[óo]lo\s+)?(?:en\s+)?(?:el|del)\s+"
    r"(?:protector|cristal\s+(?:templado|protector|de\s+protecci[óo]n))"
    r"|\bburbuja"
)
# "pantalla, bateria y tapa": a virgula de lista nao separa frases.
# Idem "pantalla, tapa y bateria cambiada" (anuncio real de 06/12/2026).
_VIRGULA_DE_LISTA = re.compile(
    rf"({_TELA}),(?=\s*(?:la\s+)?(?:bater[íi]a|c[áa]mara|tapa(?:\s+trasera)?"
    rf"|parte\s+trasera)\s+y\b)"
)
_TELA_TRASEIRA = re.compile(rf"{_TELA}\s+(?:traser[ao]|de\s+atr[áa]s)")

# A negacao vale ate a palavra do problema; "no funciona debido a un golpe"
# nega o funcionamento, nao o golpe.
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
    """Ha uma negacao pouco antes da palavra do problema?"""
    # o ultimo e o que esta mais perto do fim do trecho
    alvo = next(reversed(list(_ALVO.finditer(frase, achado.start(), achado.end()))), None)
    if alvo is None:
        return False
    antes = frase[max(0, alvo.start() - 25) : alvo.start()]
    return bool(_NEGACAO.search(antes))


# Tela apagada ou acesa e o MODO de ver o arranhao, nao defeito (10/12/2026):
# "solo se ve con la pantalla en negro", "con la pantalla encendida no se ve".
# So essas formas: "con la pantalla apagada se ven manchas" e defeito, e
# "no se ve nada" ou "la imagen" tambem.
_TELA_APAGADA = re.compile(
    rf"\bse\s+ve\s+(?:s[óo]lo\s+)?con\s+(?:la\s+|el\s+)?{_TELA}"
    r"\s+(?:encendida|apagada|en\s+negro)"
    rf"|\bcon\s+(?:la\s+|el\s+)?{_TELA}\s+(?:encendida|apagada|en\s+negro)"
    r"(?=\s+no\s+se\s+ven?\b(?!\s+(?:nada|la\s+imagen)))"
)


def _frases_limpas(texto: str | None):
    """As frases de um texto, ja sem a tela traseira e sem o protetor."""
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
    """O trecho que declara o problema, ou None."""
    # Pre-passo: o titulo pode dizer "cambiada" e a descricao "en Apple"; uma
    # troca limpa (na Apple, sem sinal de peca nao original) desculpa as demais.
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
