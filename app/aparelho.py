"""Travas de aparelho Apple que a tela (`app/tela.py`) nao cobre.

Regra do dono (06/12/2026), para iPhone:
- vidro trincado vale dos DOIS lados, mas com peso diferente (tarde de
  06/12): traseira rachada ainda interessa, pagando menos (o portao baixa o
  teto); vidro rachado sem dizer o lado cala, porque pode ser a tela;
- Face ID ou camera com defeito nunca avisa;
- iCloud preso, aparelho bloqueado por operadora, IMEI reportado ou MDM nunca
  avisam, em perfil Apple nenhum;
- o modelo escrito no TITULO vence a leitura da IA: "iPhone 14 Pro Max" lido
  como 15 Pro Max nao entra na busca do 15.

Bateria e armazenamento NAO sao trava (decisao do dono).

Le so o texto do vendedor e os `defects` que a IA copiou dele. Modulo PURO:
o portao depende dele.
"""
from __future__ import annotations

import re

# Perfis em que bloqueio de ativacao/operadora existe.
PERFIS_APPLE = frozenset({"iphone", "ipad", "watch", "macbook"})

# Ponto e virgula entre digitos nao separam: "la camara del 0,5 no enfoca".
_FRASES = re.compile(r"(?:(?<!\d)[.,]|[.,](?!\d)|[!?;()\n\r•|*])+"
                     r"|\s[-–—]\s|✅|⚠️|❌|🚫|📱|📌")

# Negacao pouco antes da palavra do problema: "sin roturas", "ni la trasera
# rota", "no esta bloqueado".
_NEGACAO = re.compile(
    r"\b(?:sin|ni|no|nunca|tampoco|nada|ning[úu]n[ao]?|jam[áa]s|cero|libre|not|sem"
    r"|nem|n[ãa]o)\b"
    r"(?:[\s/]+\w+){0,4}[\s/]*$")


def _negado(frase: str, inicio: int) -> bool:
    return bool(_NEGACAO.search(frase[max(0, inicio - 30):inicio]))


# --- Vidro traseiro ---------------------------------------------------------

# "cristal trasero" (masculino) e "tapa" sozinha tambem sao a traseira: no
# iPhone a tapa e o vidro de tras ("Estado estetico: tapa rota, pantalla
# perfecta", 06/12/2026). "tapa de la camara" e a lente.
_TRASEIRA = (r"(?:(?:tapa|parte|cristal|vidrio|cara|carcasa)\s+(?:de\s+)?"
             r"(?:traser[ao]|posterior|atr[áa]s|detr[áa]s)|traser[ao]|"
             r"(?:parte|cristal|vidrio)\s+de\s+(?:atr[áa]s|detr[áa]s)|espalda"
             r"|\btapa\b(?!\s+(?:de\s+(?:la\s+|las\s+)?|del\s+)?(?:c[áa]mara|lente"
             r"|objetivo|bater|sim|puerto|altavo|caja|funda)))")
_DANO = (r"(?:\brot[oa]s?\b|rotura|rajad|\braja\b|agrietad|grietas?\b"
         r"|estallad|quebrad|fisura|\bpartid[oa]s?\b|trencad|astillad"
         r"|resquebrajad)")
# Camera e protetor nao sao o vidro: "camara trasera rota" e outro defeito,
# "protector trasero roto" nao e defeito nenhum.
_NAO_E_VIDRO = re.compile(
    r"(?:c[áa]maras?|lentes?|objetivos?|protector(?:es)?|funda|templado)"
    r"\s+(?:de\s+(?:la\s+)?)?(?:traser[ao]s?|de\s+atr[áa]s|posterior(?:es)?)")
_REGRAS_TRASEIRA = tuple(re.compile(p) for p in (
    # "parte trasera rota", "la parte de atras esta rajada"
    rf"{_TRASEIRA}(?:(?!\bpero\b|\baunque\b|pantalla)[^\n]){{0,40}}?{_DANO}",
    # "grieta en la parte trasera", "rotura en la espalda"
    rf"{_DANO}(?:(?!\bpero\b|\baunque\b|pantalla|c[áa]mara)[^\n]){{0,30}}?"
    rf"{_TRASEIRA}",
))
# "cristal roto" sem lado: no iPhone, qualquer lado cala. Mas so quando a frase
# nao fala de camera ou protetor: "la camara tiene el cristal roto" e a lente.
_VIDRO_SEM_LADO = re.compile(rf"(?:cristal|vidrio)\s+(?:est[áa]\s+)?{_DANO}")
_OUTRO_VIDRO = re.compile(
    r"c[áa]mara|objetivo|lente|protector|templado|funda|mica|l[áa]mina")
_ALVO_DANO = re.compile(_DANO)
# "la rotura es del protector": o vidro esta inteiro.
_CULPA_DO_PROTETOR = re.compile(
    r"\b(?:es|son|del|de\s+la|en\s+el)\s+(?:s[óo]lo\s+)?(?:el\s+|la\s+)?"
    r"(?:protector|cristal\s+(?:templado|protector)|vinilo|funda)")


def vidro_trincado(*textos: str | None) -> str | None:
    """Trecho que declara vidro (traseiro ou sem lado) trincado, ou None."""
    return _vidro(textos, traseira=True, sem_lado=True)


def vidro_sem_lado(*textos: str | None) -> str | None:
    """Trecho de "cristal roto" que nao diz o lado (pode ser a tela), ou None."""
    return _vidro(textos, traseira=False, sem_lado=True)


def _vidro(textos, traseira: bool, sem_lado: bool) -> str | None:
    for texto in textos:
        texto = (texto or "").lower()
        for frase in _FRASES.split(texto):
            frase = _NAO_E_VIDRO.sub(" camara ", frase)
            if _CULPA_DO_PROTETOR.search(frase):
                continue
            regras = _REGRAS_TRASEIRA if traseira else ()
            if sem_lado and not _OUTRO_VIDRO.search(frase):
                regras = regras + (_VIDRO_SEM_LADO,)
            for regra in regras:
                for achado in regra.finditer(frase):
                    alvo = None
                    for alvo in _ALVO_DANO.finditer(
                            frase, achado.start(), achado.end()):
                        pass
                    inicio = alvo.start() if alvo else achado.start()
                    if not _negado(frase, inicio):
                        return " ".join(frase.split())
    return None


# --- Face ID e camera -------------------------------------------------------

# Regra do dono (06/12/2026, tarde): Face ID ou camera com defeito nao avisa.
# Lente rachada conta como camera com defeito, mesmo "pero hace fotos".
_FACE_ID = re.compile(
    r"face\s*id\s+(?:ya\s+)?(?:no\s+(?:funciona|va\b|furula|est[áa]\s+operativo)"
    r"|non\s+funziona|(?:est[áa]\s+)?(?:roto|estropeado|desactivado|averiado"
    r"|da[ñn]ado)|falla|ha\s+dejado|dej[óo]\s+de|ha\s+smesso)"
    r"|(?:\bsin|\bno\s+(?:le\s+)?(?:tiene|funciona|va|trabaja)(?:\s+el)?)"
    r"\s+face\s*id")
_CAMERA = (r"(?:c[áa]maras?|objetivo|lentes?|teleobjetivo|gran\s+angular|zoom"
           r"|\bx\s*[235]\b|\b[235]\s*x\b|\b0[.,]5\s*x?|selfie)")
_DEFEITO_CAMERA = (
    r"(?:no\s+(?:funciona|va\b|enfoca|abre|graba)|desenfoc"
    r"|(?:problemas?|fallos?)\s+(?:de|al|con)\s+(?:el\s+)?(?:enfoque|enfocar)"
    r"|\bvibra\b|tiembla|temblor|parpade|estropead"
    # "muestra un tono violeta" e defeito; "acabado en tono rosa" e cor
    r"|(?:muestra|sale|se\s+ve|aparece)n?\s+(?:un\s+)?tono\s+(?:violeta|morad|rosa)"
    r"|averiad|\brot[oa]s?\b|rotura|rajad|agrietad|\bda[ñn]ad|\bfalla\b"
    r"|(?:se\s+ve|sale|queda|pantalla)\s+en\s+negro"
    r"|borros|sucia\s+por\s+dentro|polvo\s+(?:dentro|interno)|manch)")
# Entre a camera e o defeito, nada de outra peca: "las camaras funcionan y la
# tapa trasera rota" e da traseira.
_OUTRA_PECA_CAMERA = (r"\sy\s|\bpero\b|\baunque\b|tapa|parte|carcasa|marco|borde"
                      r"|cristal\s+trasero|pantalla|bater|protector|funda|templad"
                      r"|altavo|micr[óo]fono|puerto|bot[óo]n|face")
_REGRAS_CAMERA = tuple(re.compile(p) for p in (
    rf"{_CAMERA}(?:(?!{_OUTRA_PECA_CAMERA})[^\n]){{0,40}}?{_DEFEITO_CAMERA}",
    # "le falla la camara delantera" (10/12/2026): verbo antes da peca
    rf"\bfall(?:a|an|[óo])\s+(?:la\s+|las\s+|el\s+)?{_CAMERA}",
    rf"(?:\brot[oa]|rajad[oa]|da[ñn]ad[oa]|estropead[oa])\s+(?:el\s+|la\s+)?"
    rf"(?:cristal\s+de\s+(?:la\s+)?)?{_CAMERA}",
))
_ALVO_CAMERA = re.compile(_DEFEITO_CAMERA)
_PROTETOR_DE_CAMERA = re.compile(
    r"protector(?:es)?\s+(?:de\s+(?:la\s+|las\s+)?)?(?:c[áa]maras?|lentes?)")


_PARENTESE_CURTO = re.compile(r"\(([\w\s]{1,15})\)")


def camera_ou_face_id(*textos: str | None) -> str | None:
    """Trecho que declara Face ID ou camera com defeito, ou None."""
    for texto in textos:
        # "la camara frontal (selfie) muestra...": parentese de uma palavra
        # nao separa frase
        texto = _PARENTESE_CURTO.sub(r" \1 ", (texto or "").lower())
        for frase in _FRASES.split(texto):
            if _FACE_ID.search(frase):
                return " ".join(frase.split())
            if _CULPA_DO_PROTETOR.search(frase):
                continue
            frase = _PROTETOR_DE_CAMERA.sub(" protector ", frase)
            for regra in _REGRAS_CAMERA:
                for achado in regra.finditer(frase):
                    alvo = None
                    for alvo in _ALVO_CAMERA.finditer(
                            frase, achado.start(), achado.end()):
                        pass
                    inicio = alvo.start() if alvo else achado.start()
                    if not _negado(frase, inicio):
                        return " ".join(frase.split())
    return None


# --- Bloqueio: iCloud, operadora, IMEI, MDM ---------------------------------

_OPERADORAS = (r"(?:operador[ao]?|compa[ñn][íi]a|movistar|vodafone|orange"
               r"|yoigo|digi|jazztel|lowi|simyo|masmovil|o2|pepephone"
               r")")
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
    # Sem a senha da conta ou do aparelho o comprador fica preso ao iCloud
    # (06/12/2026): "No se tiene acceso de la nube", "me olvide la contrasena
    # de icloud", "No recuerdo la clave pin".
    r"|\bno\s+(?:se\s+)?(?:tengo|tiene|tenemos|hay)\s+acceso\s+(?:a|de)\s+"
    r"(?:la\s+)?(?:nube|icloud|cuenta)"
    r"|(?:olvid\w*|no\s+recuerdo|no\s+me\s+acuerdo\s+de)\s+(?:la\s+|el\s+|mi\s+|su\s+)?"
    r"(?:contrase[ñn]a|clave|c[óo]digo|pin\b|patr[óo]n|cuenta\s+de\s+icloud"
    r"|id\s+de\s+apple|apple\s*id)"
    r"|\bmdm\b|gestionado\s+por\s+(?:una\s+)?empresa"
    r"|perfil\s+(?:de\s+)?(?:empresa|gesti[óo]n\s+remota)"
    r"|gesti[óo]n\s+remota")


# Lista negada inteira: "libre de iCloud, MDM y bloqueos", "libre de icloud y
# bloqueos (mdm)". A virgula e o parentese cortam a frase, e o "mdm" ficava
# sozinho, sem o "libre" que o nega. Vocabulario fechado de proposito, para o
# apagamento nao engolir o resto da frase. Medido no acervo de MacBook
# (06/12/2026): 4 dos 9 vetos por bloqueio eram anuncios assim.
_LISTA_NEGADA = re.compile(
    r"\b(?:libres?|sin|ni|cero|ning[úu]n)\s+(?:de\s+)?"
    r"(?:(?:icloud|mdm|bloqueos?|cuentas?|apple|id|sim|imei|operador[ao]?|activaci[óo]n|de|del|y|o|e"
    # "ningun" antes de "ni": senao o "ni" comia o comeco dela (10/12/2026,
    # "sin ningun tipo de bloqueo de iCloud" cortava em "ngun")
    r"|ning[úu]n|ni\b|tipo|otro|restricci[óo]n(?:es)?|gesti[óo]n|remota|empresa|perfil(?:es)?)"
    r"[\s,()/]*)+")
# Negacao DEPOIS da palavra: "MDM: ausente", "bloqueo de activacion
# desactivado".
_NEGACAO_DEPOIS = re.compile(
    r"\w*\s*(?::|est[áa]|ha\s+sido|fue)?\s*(?:desactivad|ausente|quitad|eliminad"
    r"|removid|desvinculad|borrad|fuera\b|off\b|no\b|libre)")


def bloqueio(*textos: str | None) -> str | None:
    """Trecho que declara iCloud/operadora/IMEI/MDM preso, ou None."""
    for texto in textos:
        texto = _LISTA_NEGADA.sub(" ", (texto or "").lower())
        for frase in _FRASES.split(texto):
            for achado in _BLOQUEIO.finditer(frase):
                if _negado(frase, achado.start()):
                    continue
                if _NEGACAO_DEPOIS.match(frase, achado.end()):
                    continue
                return " ".join(frase.split())
    return None


# --- Modelo do titulo -------------------------------------------------------

_MODELO_TITULO = re.compile(r"\biphone\s*(\d{1,2}|xs|xr|x|se)\b")
_GERACAO_CHAVE = re.compile(r"^iphone_(\d{1,2}|xs|xr|x|se)(?:_|$)")


def titulo_contradiz_modelo(titulo: str | None, chave: str | None) -> bool:
    """O titulo nomeia OUTRA geracao de iPhone que a chave lida pela IA?

    Usa so a primeira mencao do titulo: "iPhone 14 Pro Max (cambio por 15)"
    vale como 14. Titulo sem geracao, ou chave sem geracao, nao contradiz.
    """
    achado = _MODELO_TITULO.search((titulo or "").lower())
    da_chave = _GERACAO_CHAVE.match(str(chave or "").lower())
    if not achado or not da_chave:
        return False
    return achado.group(1) != da_chave.group(1)
