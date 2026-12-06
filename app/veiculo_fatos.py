"""Os fatos de um anuncio de carro ou moto, lidos do texto em espanhol.

Duas trilhas, e o fato vale se qualquer uma o achar:

- regex sobre titulo mais descricao COMPLETA (a IA tem limite de caracteres, e
  o acervo antigo nao tem os campos novos);
- o trecho que a IA disse ter copiado do anuncio, aceito so quando existe no
  texto, fala do assunto e nao esta negado. A IA propoe; o codigo confere.

Anuncio que nao fala de um fato nao o tem: silencio nunca desconta ponto.

Modulo PURO (nao importa nada de `app`): o portao de alerta depende dele.
"""
from __future__ import annotations

import re
import unicodedata

# fatos que descartam o anuncio
IMPORTADO = "importado"
VOLANTE_DIREITA = "volante_direita"
SEM_MATRICULA = "sem_matricula"
MOTOR_QUEBRADO = "motor_quebrado"
PARA_CONSERTO = "para_conserto"
TRES_PORTAS = "tres_portas"
# fatos que mexem na nota
EMBREAGEM = "embreagem_trocada"
CORRENTE = "corrente_trocada"
FACTURA = "factura"
PNEUS = "pneus_novos"
ITV_RECENTE = "itv_recente"
ITV_EM_VIGOR = "itv_em_vigor"
ITV_PENDENTE = "itv_pendente"

# Pedaco de frase: nao atravessa pontuacao nem marcador de lista.
_G = r"[^.,;\n*•|!?()]"
_TROCADO_M = r"(?:nuevos?|cambiados?|sustituidos?|recien(?:\s+(?:cambiados?|puestos?|hechos?))?|hechos?)"
_TROCADO_F = r"(?:nuevas?|cambiadas?|sustituidas?|recien(?:\s+(?:cambiadas?|puestas?|hechas?))?|hechas?)"

_PADROES: dict[str, tuple[str, ...]] = {
    IMPORTADO: (
        r"\bimportad[oa]\b",
        r"\bde importacion\b",
    ),
    VOLANTE_DIREITA: (
        r"volante\s+(?:a|en|por)\s+(?:la\s+)?derecha",
        r"volante\s+(?:a\s+la\s+)?inglesa",
        r"volante\s+(?:a\s+)?(?:la\s+)?derecho\b",
        r"conduccion\s+(?:a|por)\s+(?:la\s+)?derecha",
        r"\b(?:coche|vehiculo)\s+ingles\b",
        r"matricula\s+(?:inglesa|britanica)",
        # "rhd" no meio de uma lista de palavras-chave ("350z,rhd") e isca de
        # busca, nao declaracao
        r"(?<![,#])(?<![,#] )\brhd\b(?!\s?[,#])",
    ),
    SEM_MATRICULA: (
        r"(?:pendiente|falta|por)\s+(?:de\s+)?matricular(?:lo|la)?\b",
        r"\bsin\s+matricular\b",
        r"(?:sin|pendiente de)\s+matricula\b",
        r"matriculas?\s+(?:extranjera|alemana|francesa|italiana|belga|suiza|"
        r"holandesa|neerlandesa|polaca|rumana|portuguesa|inglesa|britanica)",
        r"\bno\s+(?:esta\s+)?matriculad[oa]\b",
    ),
    MOTOR_QUEBRADO: (
        # "bloqueado" entrou em 06/12/2026 (BMW avisado com "Motor bloqueado")
        r"\bmotor\s+(?:esta\s+)?(?:averiad|rot|gripad|fundid|bloquead|"
        r"reventad|clavad|muert)[oa]?\b",
        r"\bmotor\s+(?:para\s+(?:cambiar|reparar)|no\s+(?:arranca|funciona))",
        r"\bno\s+arranca\b",
        r"\bpara\s+reparar\s+(?:el\s+)?motor\b",
        r"averia\s+(?:de|en)\s+(?:el\s+)?motor",
        r"\bgripad[oa]\b",
    ),
    # Vendido a quem vai consertar (06/12/2026): "especialmente para mecanico
    # o persona que lo quiera arreglar". "Revisado por mi mecanico" nao.
    PARA_CONSERTO: (
        r"\b(?:ideal|especial(?:mente)?|solo|perfecto|apto|pensado)\s+para\s+"
        r"(?:un\s+)?mecanicos?\b",
        r"\bquien(?:es)?\s+(?:lo|la)\s+(?:quiera|quieran|pueda|puedan)\s+"
        r"(?:arreglar|reparar)\b",
        r"\bque\s+(?:lo|la)\s+(?:quiera|quieran|pueda|puedan)\s+"
        r"(?:arreglar|reparar)\b",
    ),
    EMBREAGEM: (
        rf"\b(?:embrague|bimasa){_G}{{0,40}}?\b{_TROCADO_M}\b",
        r"\b(?:nuevo|cambio de|cambiado|cambie|sustitucion de|estrenando)\s+"
        r"(?:el\s+)?(?:kit\s+(?:de\s+)?)?embrague",
    ),
    CORRENTE: (
        rf"\b(?:cadenas?(?:\s+(?:de\s+)?(?:la\s+)?distribucion)?|distribucion)\b"
        rf"{_G}{{0,30}}?\b{_TROCADO_F}\b",
        r"\bkit\s+(?:de\s+)?(?:la\s+)?(?:distribucion|cadena)" + _G +
        r"{0,30}?\b(?:nuevo|cambiado|sustituido|recien|hecho)\b",
        r"\b(?:nueva|cambio de|cambiada|cambie|cambiado|sustitucion de)\s+"
        r"(?:la\s+|el\s+)?(?:kit\s+(?:de\s+)?)?(?:cadena|distribucion)",
    ),
    FACTURA: (r"\bfacturas?\b",),
    PNEUS: (
        rf"\b(?:neumaticos|ruedas|gomas|cubiertas){_G}{{0,30}}?"
        r"\b(?:nuev[oa]s|cambiad[oa]s|recien\s+(?:cambiad|puest|estrenad)[oa]s|"
        r"(?:a|sin)\s+estrenar)\b",
        r"\b(?:cambio de|estrenando)\s+(?:los\s+|las\s+)?(?:\d\s+)?"
        r"(?:neumaticos|ruedas|gomas)",
    ),
    ITV_PENDENTE: (
        r"\bitv\s+(?:esta\s+)?(?:pendiente|caducad[ao]|vencid[ao]|sin pasar|"
        r"desfavorable|por pasar)",
        r"(?:\bsin\b|falta(?:\s+por)?(?:\s+pasar(?:le)?)?|pendiente\s+(?:de\s+)?"
        r"(?:pasar\s+)?|\bpor pasar)\s*(?:la\s+)?\bitv\b",
        r"\bno\s+(?:tiene|pasa)\s+(?:la\s+)?itv\b",
    ),
    ITV_RECENTE: (
        r"\bitv\s+(?:recien\s+(?:pasada|hecha)|nueva|acabada de pasar)",
        r"(?:recien\s+pasada|acabo de pasar(?:le)?|recien)\s+(?:la\s+)?itv\b",
    ),
    ITV_EM_VIGOR: (
        r"\bitv\s+(?:en vigor|al dia|vigente|favorable|pasada|hasta|valida)",
        r"\bitv\s+" + _G + r"{0,20}?\b20(?:2[6-9]|3\d)\b",
        r"proxima\s+itv\b",
    ),
}
_RX = {fato: tuple(re.compile(p) for p in ps) for fato, ps in _PADROES.items()}

# Palavras que invertem o fato quando vem antes dele, na mesma frase.
_NEGACAO = r"\b(?:no|nunca|sin|jamas|ni)\b"
_GUARDAS: dict[str, re.Pattern[str]] = {
    IMPORTADO: re.compile(_NEGACAO),
    # "con" nao entra: "se vende con el motor gripado" e afirmacao, e o "lo
    # compre con motor roto" de quem ja trocou o motor cai em _MOTOR_TROCADO.
    MOTOR_QUEBRADO: re.compile(_NEGACAO + r"|\b(?:cambio|cambiado|tenia|antes)\b"),
    PARA_CONSERTO: re.compile(_NEGACAO),
    FACTURA: re.compile(_NEGACAO),
    EMBREAGEM: re.compile(_NEGACAO + r"|\b(?:falta|necesita|hay que|para|pendiente|toca)\b"),
    CORRENTE: re.compile(_NEGACAO + r"|\b(?:falta|necesita|hay que|para|pendiente|toca)\b"),
    PNEUS: re.compile(_NEGACAO + r"|\b(?:necesita|hay que|falta)\b"),
}
# Dentro do proprio trecho casado: "casi nuevos", "para cambiar".
_RESSALVA = re.compile(
    r"\b(?:casi|practicamente|semi|como|para cambiar|por cambiar|pendiente)\b")
_COM_RESSALVA = (EMBREAGEM, CORRENTE, PNEUS)
# "se cambio el motor": a avaria citada e historia
_MOTOR_TROCADO = re.compile(
    r"motor\s+(?:nuevo|cambiado|sustituido)|(?:cambio|cambie)\s+(?:de\s+|el\s+)?motor")

# campo da IA -> (fato, assunto que o trecho copiado precisa ter)
CAMPOS_DA_IA: dict[str, tuple[str, str]] = {
    "trecho_importado": (IMPORTADO, r"importad|de alemania|de belgica|extranjer"),
    "trecho_volante_direita": (
        VOLANTE_DIREITA, r"volante.*(?:derech|ingles)|derecha.*volante|\brhd\b|"
                         r"(?:coche|vehiculo|matricula|version)\s+ingles"),
    "trecho_sem_matricula": (SEM_MATRICULA, r"matricul|homolog|papeles|documentacion"),
    "trecho_motor_quebrado": (
        MOTOR_QUEBRADO, r"motor|arranca|gripad|culata|biela"),
    "trecho_para_conserto": (
        PARA_CONSERTO, r"mecanic|arreglar|reparar|reparacion"),
    "trecho_embreagem_trocada": (EMBREAGEM, r"embrague|bimasa"),
    "trecho_corrente_trocada": (CORRENTE, r"cadena|distribucion"),
    "trecho_factura": (FACTURA, r"factura"),
    "trecho_pneus_novos": (PNEUS, r"neumatic|ruedas|gomas|cubiertas"),
}
_ITV_DA_IA = {"recente": ITV_RECENTE, "em_vigor": ITV_EM_VIGOR,
              "pendente": ITV_PENDENTE}

_PORTAS_3 = re.compile(r"\b(?:3|tres)\s?(?:p\b|puertas|pts\b)")
_PORTAS_5 = re.compile(r"\b(?:5|cinco)\s?(?:p\b|puertas|pts\b)")


def normalizar(texto: str | None) -> str:
    """Minusculas e sem acento, com as quebras de linha preservadas."""
    sem = unicodedata.normalize("NFKD", texto or "")
    return sem.encode("ascii", "ignore").decode().lower()


def _frase_antes(texto: str, inicio: int) -> str:
    return re.split(r"[.,;\n*•|!?]", texto[max(0, inicio - 30):inicio])[-1]


def _afirmado(fato: str, texto: str, achado: "re.Match[str]") -> bool:
    guarda = _GUARDAS.get(fato)
    if guarda is not None and guarda.search(_frase_antes(texto, achado.start())):
        return False
    return not (fato in _COM_RESSALVA and _RESSALVA.search(achado.group()))


def _fatos_do_texto(texto: str) -> set[str]:
    return {
        fato for fato, padroes in _RX.items()
        if any(_afirmado(fato, texto, m)
               for rx in padroes for m in rx.finditer(texto))
    }


def _posicao_do_trecho(trecho: object, texto: str) -> "re.Match[str] | None":
    """Onde o trecho copiado pela IA esta no texto, ou None se ela inventou."""
    if not isinstance(trecho, str):
        return None
    pedacos = normalizar(trecho).split()
    if not pedacos or len(" ".join(pedacos)) < 3:
        return None
    return re.search(r"\s+".join(map(re.escape, pedacos)), texto)


def _fatos_da_ia(dados: dict, texto: str) -> set[str]:
    saida: set[str] = set()
    for campo, (fato, assunto) in CAMPOS_DA_IA.items():
        achado = _posicao_do_trecho(dados.get(campo), texto)
        if achado is None:
            continue
        sobre = re.search(assunto, achado.group())
        if sobre is None:
            continue
        # a negacao pode estar antes do trecho ou dentro dele, antes do assunto
        posicao = achado.start() + sobre.start()
        guarda = _GUARDAS.get(fato)
        if guarda is not None and guarda.search(_frase_antes(texto, posicao)):
            continue
        if fato in _COM_RESSALVA and _RESSALVA.search(achado.group()):
            continue
        saida.add(fato)
    achado = _posicao_do_trecho(dados.get("trecho_itv"), texto)
    estado = _ITV_DA_IA.get(str(dados.get("itv") or ""))
    if estado and achado is not None and "itv" in achado.group():
        saida.add(estado)
    return saida


def fatos(titulo: str | None, descricao: str | None,
          dados: dict | None = None, portas: int | None = None) -> set[str]:
    """Tudo que se sabe do anuncio. `dados` e o payload da IA; `portas`, o campo
    do Wallapop."""
    texto = normalizar(f"{titulo or ''}.\n{descricao or ''}")
    do_texto = _fatos_do_texto(texto)
    saida = do_texto | _fatos_da_ia(dados or {}, texto)

    if MOTOR_QUEBRADO in saida and _MOTOR_TROCADO.search(texto):
        saida.discard(MOTOR_QUEBRADO)

    # ITV: um estado so. O texto manda sobre a IA; dentro dele, o pior primeiro.
    estados = (ITV_PENDENTE, ITV_RECENTE, ITV_EM_VIGOR)
    fonte = do_texto if do_texto & set(estados) else saida
    escolhido = next((e for e in estados if e in fonte), None)
    saida -= set(estados)
    if escolhido:
        saida.add(escolhido)

    # Campo e texto brigam em alguns anuncios: na duvida, nao descarta.
    tem3 = bool(_PORTAS_3.search(texto))
    tem5 = bool(_PORTAS_5.search(texto))
    if not tem5 and portas != 5 and (tem3 or portas == 3):
        saida.add(TRES_PORTAS)
    return saida
