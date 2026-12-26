"""Apple device checks not covered by the screen check (`app/tela.py`).

- Cracked back glass lowers the price ceiling; cracked glass with no side
  given blocks the alert, since it may be the screen.
- Faulty Face ID or camera blocks the alert.
- iCloud, carrier, IMEI or MDM locks block the alert on every Apple profile.
- The model written in the title wins over the model the LLM extracted.

Battery and storage are not checks. Pure module: reads only seller text.
"""

from __future__ import annotations

import re

# Profiles where activation and carrier locks exist.
PERFIS_APPLE = frozenset({"iphone", "ipad", "watch", "macbook"})

# A dot or comma between digits does not split: "la camara del 0,5 no enfoca".
_FRASES = re.compile(
    r"(?:(?<!\d)[.,]|[.,](?!\d)|[!?;()\n\r•|*])+"
    r"|\s[-–—]\s|✅|⚠️|❌|🚫|📱|📌"
)

# Negation shortly before the defect word: "sin roturas", "no esta bloqueado".
_NEGACAO = re.compile(
    r"\b(?:sin|ni|no|nunca|tampoco|nada|ning[úu]n[ao]?|jam[áa]s|cero|libre|not|sem"
    r"|nem|n[ãa]o)\b"
    r"(?:[\s/]+\w+){0,4}[\s/]*$"
)


def negado(frase: str, inicio: int) -> bool:
    return bool(_NEGACAO.search(frase[max(0, inicio - 30) : inicio]))


# --- Back glass ---------------------------------------------------------------

# A bare "tapa" is the back glass on an iPhone; "tapa de la camara" is the lens.
_TRASEIRA = (
    r"(?:(?:tapa|parte|cristal|vidrio|cara|carcasa)\s+(?:de\s+)?"
    r"(?:traser[ao]|posterior|atr[áa]s|detr[áa]s)|traser[ao]|"
    r"(?:parte|cristal|vidrio)\s+de\s+(?:atr[áa]s|detr[áa]s)|espalda"
    r"|\btapa\b(?!\s+(?:de\s+(?:la\s+|las\s+)?|del\s+)?(?:c[áa]mara|lente"
    r"|objetivo|bater|sim|puerto|altavo|caja|funda)))"
)
_DANO = (
    r"(?:\brot[oa]s?\b|rotura|rajad|\braja\b|agrietad|grietas?\b"
    r"|estallad|quebrad|fisura|\bpartid[oa]s?\b|trencad|astillad"
    r"|resquebrajad|\bda[ñn]os\s+visibles)"
)
# "camara trasera rota" is a camera defect; "protector trasero roto" is none.
_NAO_E_VIDRO = re.compile(
    r"(?:c[áa]maras?|lentes?|objetivos?|protector(?:es)?|funda|templado)"
    r"\s+(?:de\s+(?:la\s+)?)?(?:traser[ao]s?|de\s+atr[áa]s|posterior(?:es)?)"
)
_REGRAS_TRASEIRA = tuple(
    re.compile(p)
    for p in (
        # "parte trasera rota", "la parte de atras esta rajada"
        rf"{_TRASEIRA}(?:(?!\bpero\b|\baunque\b|pantalla)[^\n]){{0,40}}?{_DANO}",
        # "grieta en la parte trasera", "rotura en la espalda"
        rf"{_DANO}(?:(?!\bpero\b|\baunque\b|pantalla|c[áa]mara)[^\n]){{0,30}}?"
        rf"{_TRASEIRA}",
    )
)
# Glass with no side, in either order: "cristal estallado" or "fisura en el cristal".
_OUTRA_PECA_VIDRO = (
    r"\bpero\b|\baunque\b|c[áa]mara|objetivo|lente|protector|templado|funda|mica|l[áa]mina"
    r"|traser|atr[áa]s|detr[áa]s|posterior|tapa|espalda"
)
_LADO_TRASEIRO = r"\s+(?:de\s+)?(?:traser[ao]|posterior|atr[áa]s|detr[áa]s)"
_REGRAS_VIDRO_SEM_LADO = (
    re.compile(rf"(?:cristal|vidrio)(?!{_LADO_TRASEIRO})\s+(?:est[áa]\s+)?{_DANO}"),
    re.compile(
        rf"{_DANO}(?:(?!{_OUTRA_PECA_VIDRO})[^\n]){{0,45}}?"
        rf"(?:cristal|vidrio)\b(?!{_LADO_TRASEIRO})"
    ),
)
# Screen protectors and camera glass mentions are neutralized before matching
# unspecified glass, so "estallado el cristal aparte lleva protector" still hits.
_PROTETOR_DE_VIDRO = re.compile(
    r"(?:protector(?:es)?|l[áa]mina|mica)\s+(?:de\s+(?:la\s+|el\s+)?)?"
    r"(?:cristal(?:\s+templado)?|vidrio|pantalla|c[áa]mara)"
    r"|(?:cristal(?:es)?|vidrio)\s+(?:templado|protector|de\s+protecci[óo]n)"
    r"|(?:cristal|vidrio)\s+(?:de\s+(?:la\s+|las\s+|el\s+)?)?(?:c[áa]maras?|lentes?|objetivos?)"
)
_OUTRO_VIDRO = re.compile(r"c[áa]mara|objetivo|lente")
_ALVO_DANO = re.compile(_DANO)
# "la rotura es del protector": the glass itself is fine.
_CULPA_DO_PROTETOR = re.compile(
    r"\b(?:es|son|del|de\s+la|en\s+el)\s+(?:s[óo]lo\s+)?(?:el\s+|la\s+)?"
    r"(?:protector|cristal\s+(?:templado|protector)|vinilo|funda)"
)


def vidro_trincado(*textos: str | None) -> str | None:
    """Sentence declaring cracked back or unspecified glass, or None."""
    return _vidro(textos, traseira=True, sem_lado=True)


def vidro_sem_lado(*textos: str | None) -> str | None:
    """Sentence declaring cracked glass with no side given, or None."""
    return _vidro(textos, traseira=False, sem_lado=True)


def _vidro(textos, traseira: bool, sem_lado: bool) -> str | None:
    for texto in textos:
        texto = (texto or "").lower()
        for frase in _FRASES.split(texto):
            frase = _NAO_E_VIDRO.sub(" camara ", frase)
            if _CULPA_DO_PROTETOR.search(frase):
                continue
            regras = _REGRAS_TRASEIRA if traseira else ()
            frase_vidro = _PROTETOR_DE_VIDRO.sub(" protector ", frase)
            if sem_lado and not _OUTRO_VIDRO.search(frase_vidro):
                regras = regras + _REGRAS_VIDRO_SEM_LADO
            for regra in regras:
                alvo_frase = frase_vidro if regra in _REGRAS_VIDRO_SEM_LADO else frase
                for achado in regra.finditer(alvo_frase):
                    alvo = next(
                        reversed(
                            list(_ALVO_DANO.finditer(alvo_frase, achado.start(), achado.end()))
                        ),
                        None,
                    )
                    inicio = alvo.start() if alvo else achado.start()
                    if not negado(alvo_frase, inicio):
                        return " ".join(frase.split())
    return None


# --- Face ID and camera -------------------------------------------------------

# A cracked lens counts as a faulty camera, even "pero hace fotos".
_FACE_ID = re.compile(
    r"face\s*id\s+(?:ya\s+)?(?:no\s+(?:funciona|va\b|furula|est[áa]\s+operativo)"
    r"|non\s+funziona|(?:est[áa]\s+)?(?:roto|estropeado|desactivado|averiado"
    r"|da[ñn]ado)|falla|ha\s+dejado|dej[óo]\s+de|ha\s+smesso)"
    r"|(?:\bsin|\bno\s+(?:le\s+)?(?:tiene|funciona|va|trabaja)(?:\s+el)?)"
    r"\s+face\s*id"
)
_CAMERA = (
    r"(?:c[áa]maras?|objetivo|lentes?|teleobjetivo|gran\s+angular|zoom"
    r"|\bx\s*[235]\b|\b[235]\s*x\b|\b0[.,]5\s*x?|selfie)"
)
_DEFEITO_CAMERA = (
    r"(?:no\s+(?:funciona|va\b|enfoca|abre|graba)|desenfoc"
    r"|(?:problemas?|fallos?)\s+(?:de|al|con)\s+(?:el\s+)?(?:enfoque|enfocar)"
    r"|\bvibra\b|tiembla|temblor|parpade|estropead"
    # "muestra un tono violeta" is a defect; "acabado en tono rosa" is a color
    r"|(?:muestra|sale|se\s+ve|aparece)n?\s+(?:un\s+)?tono\s+(?:violeta|morad|rosa)"
    r"|averiad|\brot[oa]s?\b|rotura|rajad|agrietad|\bda[ñn]ad|\bfalla\b"
    r"|(?:se\s+ve|sale|queda|pantalla)\s+en\s+negro"
    r"|borros|sucia\s+por\s+dentro|polvo\s+(?:dentro|interno)|manch)"
)
# No other part between camera and defect: "las camaras funcionan y la tapa
# trasera rota" is about the back.
_OUTRA_PECA_CAMERA = (
    r"\sy\s|\bpero\b|\baunque\b|tapa|parte|carcasa|marco|borde"
    r"|cristal\s+trasero|pantalla|bater|protector|funda|templad"
    r"|altavo|micr[óo]fono|puerto|bot[óo]n|face"
)
_REGRAS_CAMERA = tuple(
    re.compile(p)
    for p in (
        rf"{_CAMERA}(?:(?!{_OUTRA_PECA_CAMERA})[^\n]){{0,40}}?{_DEFEITO_CAMERA}",
        # "le falla la camara delantera": verb before the part
        rf"\bfall(?:a|an|[óo])\s+(?:la\s+|las\s+|el\s+)?{_CAMERA}",
        rf"(?:\brot[oa]|rajad[oa]|da[ñn]ad[oa]|estropead[oa])\s+(?:el\s+|la\s+)?"
        rf"(?:cristal\s+de\s+(?:la\s+)?)?{_CAMERA}",
    )
)
_ALVO_CAMERA = re.compile(_DEFEITO_CAMERA)
_PROTETOR_DE_CAMERA = re.compile(
    r"protector(?:es)?\s+(?:de\s+(?:la\s+|las\s+)?)?(?:c[áa]maras?|lentes?)"
)


_PARENTESE_CURTO = re.compile(r"\(([\w\s]{1,15})\)")


def camera_ou_face_id(*textos: str | None) -> str | None:
    """Sentence declaring a faulty Face ID or camera, or None."""
    for texto in textos:
        # A short parenthesis like "(selfie)" does not split the sentence.
        texto = _PARENTESE_CURTO.sub(r" \1 ", (texto or "").lower())
        for frase in _FRASES.split(texto):
            if _FACE_ID.search(frase):
                return " ".join(frase.split())
            if _CULPA_DO_PROTETOR.search(frase):
                continue
            frase = _PROTETOR_DE_CAMERA.sub(" protector ", frase)
            for regra in _REGRAS_CAMERA:
                for achado in regra.finditer(frase):
                    alvo = next(
                        reversed(list(_ALVO_CAMERA.finditer(frase, achado.start(), achado.end()))),
                        None,
                    )
                    inicio = alvo.start() if alvo else achado.start()
                    if not negado(frase, inicio):
                        return " ".join(frase.split())
    return None


# --- Locks: iCloud, carrier, IMEI, MDM ----------------------------------------

_OPERADORAS = (
    r"(?:operador[ao]?|compa[ñn][íi]a|movistar|vodafone|orange"
    r"|yoigo|digi|jazztel|lowi|simyo|masmovil|o2|pepephone"
    r")"
)
_BLOQUEIO = re.compile(
    r"icloud\s+(?:est[áa]\s+)?(?:bloquead|activ[oa]\b|activad|vinculad|puest"
    r"|sin\s+quitar|del?\s+(?:anterior|otr[oa]))"
    r"|bloqueo\s+(?:de\s+)?(?:activaci|icloud)"
    rf"|\bbloquead[oa]\s+(?:por|a|con|de|en|para)\s+(?:la\s+|el\s+)?"
    rf"(?:{_OPERADORAS}|icloud|imei|apple)"
    r"|(?<!con el )(?:m[óo]vil|tel[ée]fono|iphone|ipad|reloj|watch|aparato|dispositivo"
    r"|equipo|mac(?:book)?)\s+(?:est[áa]\s+)?bloquead"
    r"|(?:imei|n[úu]mero\s+de\s+serie)\s+(?:est[áa]\s+)?(?:reportad|bloquead"
    r"|baneado|en\s+lista\s+negra)"
    r"|lista\s+negra|\bblacklist"
    rf"|(?:s[óo]lo|solamente|[úu]nicamente)\s+(?:funciona|va|vale|sirve)\s+"
    rf"(?:con|para|en)\s+(?:la\s+)?(?:sim\s+de\s+|tarjeta\s+de\s+)?"
    rf"{_OPERADORAS}"
    r"|(?:hay\s+que|tiene\s+que|necesita|falta)\s+(?:ser\s+)?liberar"
    r"|\bno\s+(?:est[áa]\s+)?liberad"
    r"|\bno\s+(?:tengo|s[ée])\s+(?:la\s+|el\s+)?(?:contrase[ñn]a|cuenta|clave"
    r"|c[óo]digo)\s+(?:de(?:l)?\s+)?(?:icloud|id|apple)"
    r"|cuenta\s+(?:de\s+)?icloud\s+(?:de(?:l)?\s+)?(?:anterior|otr[oa]"
    r"|due[ñn]o|propietari)"
    # Without the account or device password the buyer is stuck with iCloud.
    r"|\bno\s+(?:se\s+)?(?:tengo|tiene|tenemos|hay)\s+acceso\s+(?:a|de)\s+"
    r"(?:la\s+)?(?:nube|icloud|cuenta)"
    r"|(?:olvid\w*|no\s+recuerdo|no\s+me\s+acuerdo\s+de)\s+(?:la\s+|el\s+|mi\s+|su\s+)?"
    r"(?:contrase[ñn]a|clave|c[óo]digo|pin\b|patr[óo]n|cuenta\s+de\s+icloud"
    r"|id\s+de\s+apple|apple\s*id)"
    r"|\bmdm\b|gestionado\s+por\s+(?:una\s+)?empresa"
    r"|perfil\s+(?:de\s+)?(?:empresa|gesti[óo]n\s+remota)"
    r"|gesti[óo]n\s+remota"
)


# A negated list such as "libre de iCloud, MDM y bloqueos" is removed before
# splitting, or "mdm" would end up alone without its negation. The vocabulary
# is closed so the removal does not eat the rest of the sentence.
_LISTA_NEGADA = re.compile(
    r"\b(?:libres?|sin|ni|cero|ning[úu]n)\s+(?:de\s+)?"
    r"(?:(?:icloud|mdm|bloqueos?|cuentas?|apple|id|sim|imei|operador[ao]?|activaci[óo]n|de|del|y|o|e"
    # "ningun" must come before "ni", or "ni" matches its first letters.
    r"|ning[úu]n|ni\b|tipo|otro|restricci[óo]n(?:es)?|gesti[óo]n|remota|empresa|perfil(?:es)?)"
    r"[\s,()/]*)+"
)
# Negation after the word: "MDM: ausente", "bloqueo de activacion desactivado".
_NEGACAO_DEPOIS = re.compile(
    r"\w*\s*(?::|est[áa]|ha\s+sido|fue)?\s*(?:desactivad|ausente|quitad|eliminad"
    r"|removid|desvinculad|borrad|fuera\b|off\b|no\b|libre)"
)


def bloqueio(*textos: str | None) -> str | None:
    """Sentence declaring an iCloud, carrier, IMEI or MDM lock, or None."""
    for texto in textos:
        texto = _LISTA_NEGADA.sub(" ", (texto or "").lower())
        for frase in _FRASES.split(texto):
            for achado in _BLOQUEIO.finditer(frase):
                if negado(frase, achado.start()):
                    continue
                if _NEGACAO_DEPOIS.match(frase, achado.end()):
                    continue
                return " ".join(frase.split())
    return None


# --- Model in the title --------------------------------------------------------

_MODELO_TITULO = re.compile(r"\biphone\s*(\d{1,2}|xs|xr|x|se)\b")
_GERACAO_CHAVE = re.compile(r"^iphone_(\d{1,2}|xs|xr|x|se)(?:_|$)")


def titulo_contradiz_modelo(titulo: str | None, chave: str | None) -> bool:
    """True if the title names a different iPhone generation than the key.

    Only the first mention counts: "iPhone 14 Pro Max (cambio por 15)" is a 14.
    """
    achado = _MODELO_TITULO.search((titulo or "").lower())
    da_chave = _GERACAO_CHAVE.match(str(chave or "").lower())
    if not achado or not da_chave:
        return False
    return achado.group(1) != da_chave.group(1)
