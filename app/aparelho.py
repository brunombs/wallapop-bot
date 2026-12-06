"""Travas de aparelho Apple que a tela (`app/tela.py`) nao cobre.

Regra do dono (06/12/2026), para iPhone:
- vidro trincado vale dos DOIS lados: traseira rachada tambem nao avisa
  (antes so a tela da frente calava);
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

_FRASES = re.compile(r"[.!?;,()\n\r•|*]+|\s[-–—]\s|✅|⚠️|📱|📌")

# Negacao pouco antes da palavra do problema: "sin roturas", "ni la trasera
# rota", "no esta bloqueado".
_NEGACAO = re.compile(
    r"\b(?:sin|ni|no|nunca|tampoco|nada|ning[úu]n[ao]?|jam[áa]s|cero|libre|not|sem"
    r"|nem|n[ãa]o)\b"
    r"(?:[\s/]+\w+){0,4}[\s/]*$")


def _negado(frase: str, inicio: int) -> bool:
    return bool(_NEGACAO.search(frase[max(0, inicio - 30):inicio]))


# --- Vidro traseiro ---------------------------------------------------------

_TRASEIRA = (r"(?:(?:tapa|parte|cristal|vidrio|cara|carcasa)\s+(?:de\s+)?"
             r"(?:trasera|posterior|atr[áa]s|detr[áa]s)|trasera|"
             r"(?:parte|cristal|vidrio)\s+de\s+(?:atr[áa]s|detr[áa]s)|espalda)")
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
    r"\b(?:es|son|del|de\s+la|en\s+el)\s+(?:s[óo]lo\s+)?(?:el\s+)?"
    r"(?:protector|cristal\s+(?:templado|protector)|vinilo|funda)")


def vidro_trincado(*textos: str | None) -> str | None:
    """Trecho que declara vidro (traseiro ou sem lado) trincado, ou None."""
    for texto in textos:
        texto = (texto or "").lower()
        for frase in _FRASES.split(texto):
            frase = _NAO_E_VIDRO.sub(" camara ", frase)
            if _CULPA_DO_PROTETOR.search(frase):
                continue
            regras = _REGRAS_TRASEIRA
            if not _OUTRO_VIDRO.search(frase):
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
    r"|\bmdm\b|gestionado\s+por\s+(?:una\s+)?empresa"
    r"|perfil\s+(?:de\s+)?(?:empresa|gesti[óo]n\s+remota)"
    r"|gesti[óo]n\s+remota")


def bloqueio(*textos: str | None) -> str | None:
    """Trecho que declara iCloud/operadora/IMEI/MDM preso, ou None."""
    for texto in textos:
        texto = (texto or "").lower()
        for frase in _FRASES.split(texto):
            for achado in _BLOQUEIO.finditer(frase):
                if not _negado(frase, achado.start()):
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
