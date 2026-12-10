"""Spanish value signals shared by the Apple profiles, so a fix reaches all of them."""

from __future__ import annotations

import re
from collections.abc import Callable, Sequence

# "nunca se ha mojado" is praise. Only adjacent lookbehinds, so that
# "no enciende, se mojo" still matches.
_NUNCA = (
    r"(?<!nunca\sse\sa\s)(?<!nunca\sse\sha\s)(?<!nunca\sha\s)"
    r"(?<!jam[áa]s\sse\sha\s)(?<!jam[áa]s\sha\s)"
)
# "nunca se mojo" (no "ha") still counts, as test_watch expects.
# "la linterna no enciende" is about the flashlight.
_NAO_LINTERNA = (
    r"(?<!linterna\s)(?<!linterna,\s)(?<!linterna\sque\s)"
    r"(?<!linterna,\sque\s)(?<!flash\s)(?<!flash\sque\s)"
)

# Defects that zero an Apple product. Short list: anything recoverable is only a
# discount, a cracked screen included. MacBook has its own rule.
GRAVE_RX = re.compile(
    r"icloud|cuenta\s*(de\s*)?apple|(?<!sin )bloqueo\s*de\s*activaci[óo]n|activaci[óo]n\s*bloquead"
    r"|no\s*tengo\s*la\s*(cuenta|contrase[ñn]a)"
    # `\brobad` skips "comprobado". Bare `reportad` matched anti-scam warnings, so
    # it must refer to the device.
    r"|imei\s*(bloquead|reportad|sucio)"
    r"|(?:imei|m[óo]vil|tel[ée]fono|iphone|equipo)\s+(?:est[áa]\s+|fue\s+|ha\s+sido\s+)?reportad[oa]"
    r"|denunciad"
    r"|bloquead[oa]\s*(por\s*)?(la\s*)?operadora|\brobad|sustra[íi]d"
    rf"|{_NAO_LINTERNA}no\s*(enciende|arranca|da\s*imagen)"
    r"|para\s*piezas|solo\s*piezas|despiece"
    # Cover plural and unaccented verbs ("se mojo", "se mojaron"), in line with the
    # `mojado` flag below.
    rf"|{_NUNCA}(?:mojad|se\s*moj(?:[óo]|aron))|oxidad|da[ñn]o\s*por\s*agua"
    r"|se\s*cay(?:[óo]|eron)\s*al\s*agua"
    r"|r[ée]plica|clon|copia\s*exacta|\b1:1\b"
    r"|solo\s*(la\s*)?caja"
    r"|solo\s*cambio|permuto\s*solo"
)

# A negation right before a signal flips it: "pantalla nunca cambiada".
NEGACAO_RX = re.compile(r"\b(no|nunca|sin|jam[áa]s|cero)\b")
# "ni" only when adjacent; anywhere in the window it would erase unrelated
# signals.
NI_COLADO_RX = re.compile(r"\bni\s+(?:(?:la|el|una|un)\s+)?(?:pantalla\s+)?$")
# How many characters back a negation still applies.
JANELA_NEGACAO = 25

# flag -> ((pattern, apply_negation_guard), ...), in display order.
# No guard when the defect is the negation itself ("sin face id").
SINAIS: dict[str, tuple[tuple[re.Pattern[str], bool], ...]] = {
    "icloud_bloqueado": (
        (
            re.compile(
                r"icloud\s*(bloquead|con\s*cuenta)"
                r"|cuenta\s*(del\s*)?(due[ñn]o\s*)?anterior"
                r"|no\s*(tengo|s[ée])\s*la\s*contrase[ñn]a"
            ),
            False,
        ),
        # "sin bloqueo de activacion" is a selling point, so guarded.
        (re.compile(r"bloqueo\s*de\s*activaci[óo]n"), True),
    ),
    "imei_bloqueado": (
        (
            re.compile(
                r"imei\s*(bloquead|reportad|sucio)|con\s*informe"
                r"|(?:imei|m[óo]vil|tel[ée]fono|iphone|equipo)\s+(?:est[áa]\s+|fue\s+|ha\s+sido\s+)?reportad[oa]"
                r"|bloquead[oa]\s*(por\s*)?(la\s*)?operadora|\brobad|sustra[íi]d"
                r"|solo\s*(funciona\s*)?(con\s*)?sim\s*(extranjer|de\s*fuera|american)"
            ),
            True,
        ),
    ),
    "no_enciende": (
        (
            re.compile(
                _NAO_LINTERNA + r"no\s*(enciende|arranca|da\s*imagen)"
                r"|sin\s*imagen"
            ),
            False,
        ),
    ),
    "piezas": ((re.compile(r"(para|solo)\s*piezas|despiece"), False),),
    "mojado": (
        # No negation guard: it would erase water damage in "No enciende, se mojó".
        (
            re.compile(
                _NUNCA + r"(?:se\s*moj(?:[óo]|aron)|mojad)"
                r"|oxidad|da[ñn]o\s*por\s*agua"
                r"|se\s*cay(?:[óo]|eron)\s*al\s*agua"
            ),
            False,
        ),
    ),
    "face_id_inoperante": (
        (
            re.compile(
                r"face\s*id\s*(no\s*(funciona|va|reconoce)|estropead|desactivad|roto"
                r"|con\s*(fallo|problema))|sin\s*face\s*id"
            ),
            False,
        ),
    ),
    "pantalla_cambiada": (
        (
            re.compile(
                r"pantalla\s*(cambiad|no\s*original|gen[ée]ric|de\s*copia|compatible)"
                r"|pieza\s*desconocida|incell"
            ),
            True,
        ),
        # No guard: missing True Tone is the symptom of a non-original screen.
        (re.compile(r"(sin|no\s*tiene|no\s*funciona\s*el)\s*true\s*tone"), False),
    ),
    "pantalla_rota": (
        (
            re.compile(
                r"(pantalla|cristal\s*frontal)\s*(rot|rajad|agrietad|estallad)"
                r"|grieta\s*en\s*la\s*pantalla"
            ),
            True,
        ),
    ),
    "trasera_rota": (
        (
            re.compile(
                r"(cristal\s*)?traser[oa]\s*(rot|rajad|agrietad)|tapa\s*(rot|rajad|agrietad)"
                # the back described in words, without "trasera"
                r"|parte\s*(?:de\s*)?(?:atr[áa]s|detr[áa]s)"
                r"(?:(?!pantalla|\bpero\b|\baunque\b)[^.\n]){0,40}?(?:rot[oa]|rajad|agrietad)"
            ),
            True,
        ),
    ),
    "camara_o_audio": (
        (
            re.compile(
                r"c[áa]mara\s*(borros|no\s*funciona|estropead|con\s*(fallo|problema))"
                r"|micr[óo]fono\s*no|altavoz\s*(bajo|no)|auricular\s*no"
            ),
            False,
        ),
    ),
    "bateria_cambiada": ((re.compile(r"bater[íi]a\s*(cambiad|no\s*original|gen[ée]ric)"), True),),
    # Worn battery, not a replaced one. iPhone does not use it: it has
    # `battery_health_pct`.
    "bateria_degradada": (
        (
            re.compile(
                r"bater[íi]a\s*(degradad|agotad|para\s*cambiar|mal)"
                r"|salud\s*(de\s*)?bater[íi]a\s*(baja|al\s*[0-7]\d\s*%)"
            ),
            True,
        ),
    ),
    "precintado_o_garantia": (
        (
            re.compile(
                r"precintad|sin\s*abrir|applecare|garant[íi]a\s*(apple|de\s*\d|hasta)|factura"
            ),
            True,
        ),
    ),
}

# Crack with no side given: counts as the worst side, since a wrong alert costs
# more than a missed one.
TRINCO_GENERICO_RX = re.compile(r"\brot[oa]s?\b|\brajad[oa]\b|\bagrietad[oa]\b")
# Worst first; a generic crack lands on the first one the profile produces.
LADOS_DO_TRINCO = ("pantalla_rota", "trasera_rota")


# Cracked camera lens glass, not the screen.
_VIDRO_DE_CAMERA = re.compile(
    r"(?:cristal|vidrio)\s+(?:de\s+)?(?:la\s+|una\s+|las\s+|el\s+)?"
    r"(?:c[áa]maras?|lentes?|objetivos?)\b[^.\n]{0,25}?(?:rot[oa]|rajad|agrietad)"
)


def afirmado(rx: re.Pattern[str], texto: str, guarda: bool) -> bool:
    """The signal appears without a negation right before it."""
    for m in rx.finditer(texto):
        if not guarda:
            return True
        if not (
            NEGACAO_RX.search(texto[max(0, m.start() - JANELA_NEGACAO) : m.start()])
            or NI_COLADO_RX.search(texto[max(0, m.start() - 25) : m.start()])
        ):
            return True
    return False


def construir_text_flags(nomes: Sequence[str]) -> Callable[[str], list[str]]:
    """A profile's `text_flags`. Unknown names fail at import, so typos surface."""
    desconhecidos = [n for n in nomes if n not in SINAIS]
    if desconhecidos:
        raise KeyError(f"sinais inexistentes em senales_es: {desconhecidos}")
    escolhidos = set(nomes)
    # Table order, so every profile lists flags the same way.
    tabela = tuple((nome, SINAIS[nome]) for nome in SINAIS if nome in escolhidos)
    lados = tuple(lado for lado in LADOS_DO_TRINCO if lado in escolhidos)

    def text_flags(texto: str) -> list[str]:
        t = (texto or "").lower()
        flags: list[str] = []
        for nome, padroes in tabela:
            if any(afirmado(rx, t, guarda) for rx, guarda in padroes):
                flags.append(nome)
        if (
            lados
            and not any(lado in flags for lado in lados)
            and afirmado(TRINCO_GENERICO_RX, _VIDRO_DE_CAMERA.sub(" ", t), True)
        ):
            flags.append(lados[0])
        return flags

    return text_flags
