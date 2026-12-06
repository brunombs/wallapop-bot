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
_FRASES = re.compile(r"[.!?;,()\n\r•|*]+|\s[-–—]\s|✅|⚠️|📱|📌")

_TELA = (r"(?:pantall?a|display|screen|ecr[ãa]|cristal\s+(?:frontal|delantero|superior"
         r"|de\s+delante))")

# Outra peca (ou o protetor) entre a tela e o problema: o problema e dela.
_OUTRA_PECA = (r"traser|atr[áa]s|posterior|tapa|c[áa]mara|lente|bater[íi]a"
               r"|carcasa|chasis|marco|borde|protector|templado|l[áa]mina"
               r"|bot[óo]n|face|altavoz|micr[óo]fono|teclado|correa|caja|puerto"
               r"|trackpad|cargador|funda|\bpero\b|\baunque\b|\bsolo\b")
_VAO = rf"(?:(?!{_OUTRA_PECA})[^\n]){{0,45}}?"
# "pantalla, bateria y tapa" chega aqui ja cortado na virgula; o "y" nao corta.
_LISTA = (r"(?:\s+y\s+(?:la\s+)?(?:bater[íi]a|c[áa]mara|(?:tapa|parte)"
          r"(?:\s+trasera)?))*(?:\s+(?:delantera|frontal)\s+y\s+(?:la\s+)?"
          r"trasera)?")

_DANO = (r"(?:\brot[oa]s?\b|rotura|rajad|agrietad|grieta|estallad|quebrad"
         r"|fisura|\bpartid[oa]|trencad|da[ñn]ad|averiad|despegad|\bgolpe|l[íi]neas?\b|franja"
         r"|ra[yl]+a\s+(?:verde|rosa|blanca|vertical|horizontal)|mancha"
         r"|punt(?:o|ito)s?\s+(?:negr|oscur|muert|blanc)|p[íi]xel(?:es)?\s+"
         r"(?:muert|oscur|quemad|negr|blanc|verde|encendid|fij)|en\s+negro|parpade"
         r"|no\s+(?:va\b|funciona|responde|enciende|se\s+ve))")
_TROCA = (r"(?:(?:se\s+tiene\s+que|hay\s+que|para)\s+cambiar|cambiad|cambi[óée]\b|sustituid|reemplazad|reparad|compatible"
          r"|gen[ée]ric|incell|(?:hard|soft)[\s-]*oled|de\s+copia"
          r"|no\s+(?:es\s+|son\s+)?(?:la\s+)?original)")

# Frase que fala de camera, capa ou caixa: o pixel/mancha e dela, nao da tela.
_OUTRA_COISA = (r"c[áa]mara|objetivo|lente|funda|caja|carcasa|traser|atr[áa]s"
                r"|foto|imagen|zoom|bolso|piel")

_ARTIGO = r"(?:\s+(?:la|una|de|el|del))*\s+"

_REGRAS = tuple(re.compile(p) for p in (
    # "pantalla ... rota"
    rf"{_TELA}{_LISTA}{_VAO}{_DANO}",
    # "pantalla ... cambiada"; "cambiada la bateria" fala de outra peca
    rf"{_TELA}{_LISTA}{_VAO}{_TROCA}(?!\w*\s+(?:la|el)\s+(?:{_OUTRA_PECA}))",
    # "grieta en la esquina de la pantalla"
    rf"(?:rot[oa]\b|rotura|grieta|fisura|\bgolpe|mancha|l[íi]nea|franja"
    rf"|punt(?:o|ito)s?\s+(?:negr|oscur|muert|blanc)\w*|p[íi]xel(?:es)?\s+"
    rf"(?:muert|oscur|quemad|negr|blanc|verde|fij)\w*|da[ñn][oó]\b|da[ñn]ad[oa]\s+en)"
    rf"(?:(?!{_OUTRA_PECA}|\sy\s)[^\n]){{0,60}}?{_TELA}",
    # "cambio de pantalla", "le cambie la pantalla", "hay que cambiarle la..."
    rf"(?:(?:re)?cambio\s+de\s+|(?:cambi(?:ad[oa]|ar(?:le)?|[óée]|e)|sustituir"
    rf"|reemplazar|reparar){_ARTIGO}){_TELA}",
    # "pantalla nueva" e peca trocada; "pantalla como nueva" e conservacao
    rf"{_TELA}\s+(?:es\s+|est[áa]\s+)?(?:nueva|reci[ée]n\s+(?:puesta|"
    rf"cambiada))",
    r"(?:sin|no\s+tiene|no\s+funciona\s+el)\s+true\s*tone",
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
    rf"|manchas?\b)(?!(?:(?!\n).){{0,40}}?(?:{_OUTRA_PECA}))",
    r"t[áa]ctil\s+no\s+(?:funciona|va|responde)",
))

# Protetor de tela sai do texto antes de procurar a tela.
_PROTETOR = re.compile(
    rf"{_TELA}\s+protectora?\b|(?:protector(?:es)?|cristal(?:es)?\s+(?:templado|protector)|l[áa]mina"
    rf"|mica)(?:\s+(?:de|para))?(?:\s+(?:la|el))?\s*(?:{_TELA})?")
_CULPA_DO_PROTETOR = re.compile(
    r"\b(?:es|son|sobre)\s+(?:s[óo]lo\s+)?(?:en\s+)?(?:el|del)\s+"
    r"(?:protector|cristal\s+(?:templado|protector))")
# "pantalla, bateria y tapa": a virgula de lista nao separa frases.
_VIRGULA_DE_LISTA = re.compile(
    rf"({_TELA}),(?=\s*(?:la\s+)?(?:bater[íi]a|c[áa]mara)\s+y\b)")
_TELA_TRASEIRA = re.compile(rf"{_TELA}\s+(?:traser[ao]|de\s+atr[áa]s)")

# A negacao vale ate a palavra do problema; "no funciona debido a un golpe"
# nega o funcionamento, nao o golpe.
_NEGACAO = re.compile(
    r"\b(?:sin|ni|no|nunca|tampoco|nada|ning[úu]n[ao]?|jam[áa]s|cero|sem|nem"
    r"|n[ãa]o)\b"
    r"(?:\s+(?!funciona|va\b)\w+){0,4}\s*$")
_ALVO = re.compile(rf"{_DANO}|{_TROCA}|(?:re)?cambi|sustitu|reemplaz|repar"
                   r"|p[íi]xel|punt(?:o|ito)s?\b|mancha")


def _negado(frase: str, achado: re.Match) -> bool:
    """Ha uma negacao pouco antes da palavra do problema?"""
    alvo = None
    for alvo in _ALVO.finditer(frase, achado.start(), achado.end()):
        pass  # fica o ultimo: e o que esta mais perto do fim do trecho
    if alvo is None:
        return False
    antes = frase[max(0, alvo.start() - 25):alvo.start()]
    return bool(_NEGACAO.search(antes))


def problema_de_tela(*textos: str | None) -> str | None:
    """O trecho que declara o problema, ou None."""
    for texto in textos:
        texto = _VIRGULA_DE_LISTA.sub(r"\1 y", (texto or "").lower())
        for frase in _FRASES.split(texto):
            if _CULPA_DO_PROTETOR.search(frase):
                continue
            frase = _TELA_TRASEIRA.sub(" trasera ", frase)
            frase = _PROTETOR.sub(" protector ", frase)
            for regra in _REGRAS:
                for achado in regra.finditer(frase):
                    if not _negado(frase, achado):
                        return " ".join(frase.split())
    return None
