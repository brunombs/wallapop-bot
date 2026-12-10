"""Ray-Ban Meta profile. Key: `rayban_meta_{gen}_{frame}`.

No proof of generation in the text means no key: gens look alike but differ in price.
"""

from __future__ import annotations

import re
import unicodedata

from app.products import senales_es
from app.products.base import ProductProfile, register, texto_forte
from app.products.canon import para_inteiro as _to_int
from app.products.canon import texto_comparavel as _texto

_GEN_MIN = 2
_GEN_MAX_CONHECIDA = 3  # 4+ accepted by rule
# Gen 1 is out of scope but recognized, so it stays silent.
_ANO_POR_GERACAO = {1: 2023, 2: 2025, 3: 2026}

# Model code printed on the temple, the strongest proof of generation since the
# seller copies it from the label. Unlisted codes prove nothing.
_GERACAO_POR_CODIGO = {
    "4006": 1,
    "4008": 1,
    "4009": 1,
    "4010": 1,
    "4012": 2,
    "4013": 2,
    "4014": 2,
    "4011": 3,
    "4015": 3,
    "4016": 3,  # 4016 is the aviator
}
_ARMACOES = ("wayfarer", "skyler", "headliner")
_LENTES = ("sol", "transitions", "graduada", "clara")

_PREFIXO = "rayban_meta"

# Shown on the dashboard.
_SEM_GERACAO = "geração não declarada"


# Sentence punctuation only (parentheses and hyphens occur inside the product
# name), plus line breaks and bullets, since many descriptions are bare lists.
_PAUSA_RX = re.compile(r"[.,;:!?\n\r•*]+")
_PONTO_DE_ABREVIATURA_RX = re.compile(r"(\d)\.\s*(?=(?:a|o|ra|da|do|er)\s*gen)|(gen)\.\s*(?=\d)")


def _texto_pausado(valor: str | None) -> str:
    """Like `_texto`, but sentence punctuation becomes a "|" barrier."""
    if not valor:
        return ""
    s = unicodedata.normalize("NFKD", str(valor).strip().lower())
    s = "".join(c for c in s if not unicodedata.combining(c))
    # Dots inside abbreviations ("1.ª", "gen. 2") do not end a sentence.
    s = _PONTO_DE_ABREVIATURA_RX.sub(r"\1\2", s)
    s = _PAUSA_RX.sub(" | ", s)
    s = re.sub(r"[^a-z0-9|]+", " ", s)
    return re.sub(r"\s+", " ", s).strip()


# Generation evidence: the word ("gen"), an exclusive feature, the model code or
# a numeral right after the name. Spanish ordinals come in many spellings.
_ORDINAL = r"(?:a|o|ra|da|do|er|ro|th|nd|rd|st)?"
_GEN_RX = re.compile(
    r"\bgen(?:eracion)?\s*([1-9])\b"
    rf"|\b([1-9]){_ORDINAL}\s*gen(?:eracion)?\b"
)
_GEN_POR_EXTENSO = {"primera": 1, "segunda": 2, "tercera": 3, "cuarta": 4}
_GEN_EXTENSO_RX = re.compile(r"\b(primera|segunda|tercera|cuarta)\s*generacion\b")
# 3K video is exclusive to gen 2.
_GEN2_SINAL_RX = re.compile(r"\b3k\b")
_CODIGO_RX = re.compile(r"\b(?:rw|rb)\s*(\d{4})(?!\d)")
# "G1", "G2"; the word boundary skips "G15" (the classic green lens).
_G_RX = re.compile(r"\bg([1-3])\b")
# Bare numeral after the name ("Ray-Ban Meta 2"). Quantities, durations and swap
# offers are filtered out.
_NUMERAL_NU_RX = re.compile(
    r"\bmeta\s+(?:(?:ai|ia)\s+)?(?:(?:wayfarer|skyler|headliner)\s+)?([1-3])\b"
)
_TROCA_ANTES_RX = re.compile(r"\b(?:cambio|cambiar|cambiaria|intercambio)\s+(?:\w+\s+){0,3}$")

# Units after a mention that show it was a quantity or duration ("gen 2 unidades").
_RUIDO_APOS_MENCAO = re.compile(
    r"^\s*(?:eur|euros?|pavos|gb|tb|dias?|semanas?|meses?|a[nñ]os?"
    r"|unidades?|uds?|piezas?|pares?|fotos?|km|cm|veces|vez|usos?|horas?|x)\b"
)


def _sem_ruido(texto: str, m: re.Match[str]) -> bool:
    """The mention is not followed by a unit that disproves it."""
    return not _RUIDO_APOS_MENCAO.match(texto[m.end() :])


# "no son las gen 2": negation within two words and the same sentence. A wider
# window would drop "no incluye estuche pero son gen 2".
_NEGACAO_DA_GERACAO_RX = re.compile(r"\b(?:no|ni|tampoco|jam[áa]s|nunca)\b(?:\s+\w+){0,2}\s*$")


def _negada(texto: str, m: re.Match[str]) -> bool:
    """The mention follows a negation in the same sentence."""
    antes = texto[: m.start()].rsplit("|", 1)[-1]
    return bool(_NEGACAO_DA_GERACAO_RX.search(antes))


def _mencoes_de_geracao(texto: str, guarda_negacao: bool = True) -> list[tuple[int, re.Match[str]]]:
    """(generation, match) for each generation named, in text order."""
    achadas: list[tuple[int, re.Match[str]]] = []

    def vale(m: re.Match[str]) -> bool:
        return _sem_ruido(texto, m) and not (guarda_negacao and _negada(texto, m))

    for m in _GEN_RX.finditer(texto):
        if vale(m):
            achadas.append((int(m.group(1) or m.group(2)), m))
    for m in _GEN_EXTENSO_RX.finditer(texto):
        if vale(m):
            achadas.append((_GEN_POR_EXTENSO[m.group(1)], m))
    achadas += [(2, m) for m in _GEN2_SINAL_RX.finditer(texto) if vale(m)]
    for m in _CODIGO_RX.finditer(texto):
        ger = _GERACAO_POR_CODIGO.get(m.group(1))
        if ger is not None:
            achadas.append((ger, m))
    achadas += [(int(m.group(1)), m) for m in _G_RX.finditer(texto) if vale(m)]
    for m in _NUMERAL_NU_RX.finditer(texto):
        antes = texto[: m.start()].rsplit("|", 1)[-1]
        if vale(m) and not _TROCA_ANTES_RX.search(antes):
            achadas.append((int(m.group(1)), m))
    return sorted(achadas, key=lambda par: par[1].start())


def _geracoes_no_texto(texto: str) -> set[int]:
    return {ger for ger, _m in _mencoes_de_geracao(texto)}


def _normalize(geracao=None) -> str | None:
    """Generation -> canonical key, or None (gen 1 or undeclared)."""
    ger = _to_int(geracao)
    if ger is None or ger < _GEN_MIN:
        return None
    return f"{_PREFIXO}_{ger}"


def _unknown_spec(data: dict) -> str | None:
    """Dashboard counter for undeclared generations; takes the effective payload."""
    if _to_int(data.get("geracao")) is None:
        return _SEM_GERACAO
    return None


def _build_keys(data: dict):
    """Extracted data -> (variant_key, fallback_key, assumed specs)."""
    model = _normalize(data.get("geracao"))
    if model is None:
        return None, None, []
    armacao = _texto(data.get("armacao"))
    if armacao in _ARMACOES:
        return f"{model}_{armacao}", model, []
    return model, model, []


# Match the whole key shape, so an old or odd key stored in the database cannot
# raise inside a notification.
_CHAVE_RX = re.compile(rf"^{_PREFIXO}_(\d+)(?:_({'|'.join(_ARMACOES)}))?$")


def _label(variant_key: str | None) -> str:
    """Human label of the variant for notifications."""
    m = _CHAVE_RX.match(variant_key or "")
    if m is None:
        return "Ray-Ban Meta nao identificado"
    ger, armacao = m.groups()
    nome = f"Ray-Ban Meta gen {ger}"
    return f"{nome} {armacao.title()}" if armacao else nome


# Batch models predate gen 2 and refuse it in bulk, so the prompt has to state
# that it exists.
_PROMPT_RULES = """\
- As Ray-Ban Meta gen 2 (setembro de 2025, video 3K) e gen 3 (2026) EXISTEM. A Meta \
lanca geracao nova com frequencia: gen 4 ou maior e REAL quando anunciada, preencha \
normalmente e NAO recuse. NUNCA registre em `inconsistencies` que a gen 2 ou a gen 3 \
nao existem.
- Os anuncios estao em ESPANHOL (Wallapop, Espanha).
- `is_target`: false para Ray-Ban comum (sem camera), Ray-Ban Stories (2021), \
Ray-Ban Display, Oakley Meta, oculos genericos com camera e fundas/estuches \
vendidos sozinhos.
- `geracao`: o numero, SOMENTE se o anuncio disser ("gen 2", "segunda generacion", \
"Ray-Ban Meta 2", "1ra gen"), citar o codigo do modelo (RW4006/RW4008/RW4009/RW4010 = 1, \
RW4012/RW4013/RW4014 = 2, RW4011/RW4015/RW4016 = 3) ou o video 3K (gen 2). NAO deduza \
pela data nem pelo preco: se o anuncio nao diz, OMITA o campo.
- `armacao`: "wayfarer", "skyler" ou "headliner", so com mencao explicita.
- `lente`: "sol", "transitions", "graduada" ou "clara", so com mencao explicita.
- SINAIS QUE DESVALORIZAM (em `defects`): lentes rayadas, bisagra floja, bateria \
degradada, no enciende/no conecta, mojado, sin estuche de carga, "solo caja", \
"solo cambio". REPLICA e praga nesta categoria: qualquer mencao a replica, copia, \
1:1, "tipo ray-ban" e `is_target` false.
- `defects`: copie com a palavra do vendedor se faltar o estojo de carga ("sin \
estuche", "solo las gafas"), se o estojo nao carrega, se a lente esta rayada ou rota, \
se a patilla/bisagra esta rota, se camara, audio, microfono ou bluetooth falham e se \
as lentes sao graduadas."""

_EXTRA_FIELDS = {
    "geracao": {"type": "integer"},
    "armacao": {"type": "string", "enum": ["wayfarer", "skyler", "headliner", "unknown"]},
    "lente": {"type": "string", "enum": ["sol", "transitions", "graduada", "clara", "unknown"]},
}


# Corroboration: the variant key only uses specs backed by evidence.

_ECO_ARMACAO: dict[str, re.Pattern[str]] = {nome: re.compile(rf"\b{nome}\b") for nome in _ARMACOES}

# Lenses are informative only. "clara" alone is a common adjective, so it needs
# the noun.
_ECO_LENTE: dict[str, re.Pattern[str]] = {
    "sol": re.compile(r"\bde\s*sol\b|\bsolares\b|\bpolarizad"),
    "transitions": re.compile(r"\btransitions?\b|\bfotocrom[áa]tic"),
    "graduada": re.compile(r"\bgraduad[ao]s?\b|\bcon\s*graduaci[óo]n\b"),
    "clara": re.compile(r"\b(?:lentes?|cristales?)\s*(?:clar[ao]s?|transparentes?)\b"),
}


def _corroborate(data: dict, strong: str, weak: str) -> tuple[dict, dict]:
    eff = dict(data)
    ev: dict = {}
    # Generation must not cross sentence punctuation; the frame echo may.
    forte_pausado = _texto_pausado(strong)
    forte, fraco = _texto(strong), _texto(weak)
    tudo = forte + " " + fraco

    # Generation is read from the seller's text only and overrides the AI. If
    # several are named, take the cheapest.
    gers = _geracoes_no_texto(forte_pausado)
    if gers:
        eff["geracao"] = min(gers)
        ev["model"] = ev["geracao"] = "text"
    else:
        # no proof, no key
        eff["geracao"] = None
        ev["model"] = ev["geracao"] = "none"

    # The frame only refines the key, so structured attributes may echo it.
    armacao = _texto(data.get("armacao"))
    if armacao in _ARMACOES:
        rx = _ECO_ARMACAO[armacao]
        if rx.search(forte):
            ev["armacao"] = "text"
        elif rx.search(fraco):
            ev["armacao"] = "props"
        else:
            eff["armacao"] = None  # `_build_keys` stays on the coarse key
            ev["armacao"] = "none"
    lente = _texto(data.get("lente"))
    if lente in _LENTES and not _ECO_LENTE[lente].search(tudo):
        eff["lente"] = None
        ev["lente"] = "none"
    return eff, ev


# Sibling products in the title. No in-scope override: gen 2 sellers do not
# write "stories".
_TITULO_FORA_RX = re.compile(r"\bstories\b|\bdisplay\b|\boakley\b")


# See `palavra_do_produto` in base.py. "Gafas" alone would match any sunglasses.
_PALAVRA_RX = re.compile(r"ray\s*-?\s*ban|\bmeta\b|wayfarer|skyler|headliner|smart\s*glasses")


def _out_of_scope(titulo: str | None) -> bool:
    """The title names a sibling product, so skip the detail request."""
    return bool(_TITULO_FORA_RX.search(_texto(titulo)))


# Both Portuguese and Spanish negations, since the AI may answer in either.
_NEGACAO_DE_MODELO_RX = re.compile(
    r"n[ãa]?o\s+existe|inexistente|n[ãa]?o\s+(?:foi\s+|fue\s+)?lan[çcz]ad"
)
# Max distance between mention and negation for it to be about the mention.
_PERTO = 40


def _denied_spec(data: dict) -> str | None:
    """A catalog generation the AI rejected as non-existent."""
    if data.get("is_target"):
        return None
    for item in data.get("inconsistencies") or []:
        texto = _texto_pausado(str(item))
        neg = _NEGACAO_DE_MODELO_RX.search(texto)
        if not neg:
            continue
        # no negation guard: the sentence is a negation
        for ger, m in _mencoes_de_geracao(texto, guarda_negacao=False):
            if ger < _GEN_MIN:
                continue
            if min(abs(m.start() - neg.end()), abs(neg.start() - m.end())) <= _PERTO:
                return f"{_PREFIXO}_{ger}"
    return None


_GRAVE_RX = senales_es.GRAVE_RX

# Listed explicitly so a new shared flag does not change this profile. No screen,
# SIM or Face ID flags apply.
_FLAGS = (
    "no_enciende",
    "piezas",
    "mojado",
    "bateria_degradada",
    "precintado_o_garantia",
)

_text_flags_compartilhados = senales_es.construir_text_flags(_FLAGS)

# (flag, pattern, apply_negation_guard). The filler between noun and defect never
# crosses a negation, which would hide "sin rayas" from the guard.
_ENCHIMENTO = r"(?:(?!\b(?:no|sin|ni|nunca|jam[áa]s|cero)\b)\w+\s+){0,3}"
# scratch spellings
_RISCO = r"ray(?:a|ad)|ara[ñn]az|ara[ñn]ad"
# If another profile needs one of these, move it to `senales_es` (tested).
_SINAIS_RAYBAN: tuple[tuple[str, re.Pattern[str], bool], ...] = tuple(
    (nome, re.compile(padrao), guarda)
    for nome, padrao, guarda in (
        # Scratched lens, in both word orders.
        ("lente_rayada", rf"(lente|cristal)e?s?\s*{_ENCHIMENTO}({_RISCO})", True),
        ("lente_rayada", rf"({_RISCO})[oa]?s?\s+{_ENCHIMENTO}(lente|cristal)", True),
        ("bisagra_floja", r"bisagra\s*(floj|rot|suelt)", True),
        # The case is the charger, and "funda" often means the case. A missing wall
        # "cargador" does not count.
        (
            "sin_estuche",
            r"\bsin\s+(?:el\s+|la\s+|su\s+)?(?:estuche|funda)"
            r"|\bno\s+(?:incluye|tiene|trae|lleva|viene\s+con)\s+(?:el\s+|la\s+|su\s+)?"
            r"(?:estuche|funda)"
            r"|\bperd[ií]\s+(?:el\s+|la\s+)?(?:estuche|funda)",
            False,
        ),
        # Cracked lens, or sold without lenses.
        (
            "lente_rota",
            rf"(lente|cristal)e?s?\s*{_ENCHIMENTO}(rot[oa]s?\b|partid|rajad|agrietad|quebrad)",
            True,
        ),
        (
            "lente_rota",
            r"\b(?:sin|no\s+lleva(?:n)?)\s+(?:los\s+)?(?:cristales|lentes)\b"
            r"(?!\s+(?:rayad|ara[ñn]|graduad|de\s+repuesto|extra))",
            False,
        ),
        # Broken temple; a loose hinge is only a discount.
        (
            "patilla_rota",
            rf"(patilla|varilla|bisagra)s?\s*{_ENCHIMENTO}(rot[oa]s?\b|partid|rajad|despegad)",
            True,
        ),
        # Faulty smart features: camera, audio, microphone, connection.
        (
            "falla_funcion",
            r"(c[áa]mara|altavo\w*|audio|sonido|micr[óo]\w*|bluetooth|bot[óo]n|t[áa]ctil"
            r"|bater[íi]a|funciones\s+inteligentes)s?\s+(?:\w+\s+){0,2}"
            r"(?:no\s+(?:funcion|va\b|se\s+oye|conecta|graba|responde)|falla|estropead"
            r"|da\s+problemas)",
            True,
        ),
        # Dead pair. Hypotheticals ("si no funciona") do not count.
        (
            "no_funciona",
            r"(?<!que )(?<!si )\bno\s+(?:se\s+)?(?:funcionan?|cargan?|encienden?|conectan?)\b",
            False,
        ),
    )
)

# Prescription lenses left by the owner block the alert only when the original
# lens is not included. "apta para lentes graduadas" is about the frame.
_GRADUADA_RX = re.compile(r"graduad[oa]s?\b|graduaci[óo]n\b")
_GRADUADA_NAO_E_LENTE_RX = re.compile(
    r"(?:apt[oa]s?|admite|compatibles?|preparad[oa]s?|optimizad[oa]s?|permite|pueden?"
    r"|poder\s+ser|para\s+(?:poder\s+)?(?:ponerl[oa]s|ser)|cambiar\s+los\s+cristales"
    r"|necesito|uso|llevo|mis|m[íi]os|tipos|compr)"
    r"[^.\n|]{0,40}$"
)
_GRADUADA_NEGADA_RX = re.compile(r"(?:\bno\b|\bsin\b|\bni\b)[\W_]*(?:\w+[\W_]+){0,2}$")
# the original lens is included
_ORIGINAL_JUNTO_RX = re.compile(
    r"original(?:es)?\b|conserv|a\s+estrenar|sin\s+estrenar|de\s+regalo|incluy|repuesto"
    r"|se\s+puede\s+cambiar|tambi[ée]n\s+(?:los|las)\s+(?:cristales|lentes)"
)


def _graduada_sem_original(texto: str) -> bool:
    """Prescription lens installed and no original lens included."""
    instalada = False
    for m in _GRADUADA_RX.finditer(texto):
        antes = texto[max(0, m.start() - 60) : m.start()]
        antes = re.split(r"[.\n!?;]", antes)[-1]
        if _GRADUADA_NAO_E_LENTE_RX.search(antes) or _GRADUADA_NEGADA_RX.search(antes):
            continue
        instalada = True
        break
    if not instalada:
        return False
    # "originales" counts only near lens words, not the box or case.
    for m in _ORIGINAL_JUNTO_RX.finditer(texto):
        perto = texto[max(0, m.start() - 50) : m.end() + 50]
        if re.search(r"cristal|lente", perto):
            return False
    return True


# Wider negation guard, limited to the signal's clause, so that "ningún golpe ni
# rayada" is not read as a scratch and does not block a good listing.
_NEGACAO_LOCAL_RX = re.compile(r"\b(?:no|nunca|sin|jam[áa]s|cero|ni|ning[uú]n[oa]?|nada)\b")
_JANELA_LOCAL = 30


def _afirmado(rx: re.Pattern[str], texto: str, guarda: bool) -> bool:
    for m in rx.finditer(texto):
        if not guarda:
            return True
        antes = re.split(r"[.,;:!?\n]", texto[max(0, m.start() - _JANELA_LOCAL) : m.start()])[-1]
        if not _NEGACAO_LOCAL_RX.search(antes):
            return True
    return False


def _text_flags(texto: str) -> list[str]:
    """Flags from the seller's full title and description."""
    t = (texto or "").lower()
    flags = _text_flags_compartilhados(t)
    for nome, rx, guarda in _SINAIS_RAYBAN:
        # avoid charging a flag twice
        if nome not in flags and _afirmado(rx, t, guarda):
            flags.append(nome)
    if _graduada_sem_original(t):
        flags.append("graduada_sin_original")
    for tipo in _LENTES:
        if _ECO_LENTE[tipo].search(t):
            flags.append(f"lente_{tipo}")
    return flags


# Flags that never alert, however cheap: the pair must be ready to resell. A
# linked Meta account is not one, as it only shows up as "desvinculadas".
VETOS: dict[str, str] = {
    "sin_estuche": "sem estojo de carga",
    "lente_rayada": "lente riscada",
    "lente_rota": "lente quebrada ou ausente",
    "patilla_rota": "haste quebrada",
    "falla_funcion": "camera, audio ou conexao com defeito",
    "no_funciona": "nao funciona, nao carga ou nao liga",
    "graduada_sin_original": "lente graduada sem a original",
}


def veto_de_oculos(titulo: str | None, descricao: str | None, *defeitos: str) -> str | None:
    """Why this pair is not worth alerting, or None."""
    texto = texto_forte(titulo, descricao).lower()
    flags = set(_text_flags(texto))
    for d in defeitos:
        flags |= set(_text_flags(str(d).lower())) - {"graduada_sin_original"}
    for flag, motivo in VETOS.items():
        if flag in flags:
            return motivo
    return None


# Score points. Serious flags already zero the score; lens flags are
# informative.
_PESOS: dict[str, int] = {
    "lente_rayada": -8,
    "bisagra_floja": -6,
    "bateria_degradada": -6,
    "sin_estuche": -3,
    "precintado_o_garantia": 3,
}


def _score_penalty(ext: dict) -> float:
    """Sum of the signals."""
    return float(sum(_PESOS.get(f, 0) for f in ext.get("flags") or []))


PROFILE = ProductProfile(
    key="rayban",
    display_name="Ray-Ban Meta",
    # brand names are not pluralized
    display_name_plural="Ray-Ban Meta",
    noun="Ray-Ban Meta",
    prompt_rules=_PROMPT_RULES,
    extra_fields=_EXTRA_FIELDS,
    build_keys=_build_keys,
    unknown_spec=_unknown_spec,
    denied_spec=_denied_spec,
    grave_defect_rx=_GRAVE_RX,
    text_flags=_text_flags,
    score_penalty=_score_penalty,
    out_of_scope=_out_of_scope,
    palavra_do_produto=_PALAVRA_RX,
    label=_label,
    corroborate=_corroborate,
    spec_props=("brand", "model", "condition"),
    # A scratched gen 2 sells below the default floor.
    ref_price_floor_eur=80,
    example_url=("https://es.wallapop.com/search?keywords=ray-ban%20meta&min_sale_price=100"),
)

register(PROFILE)
