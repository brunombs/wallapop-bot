"""Apple Watch profile: Series 10+, every Ultra, no SE.

Keys: `watch_series_{gen}_{case}_{material}_{gps|cell}` or `watch_ultra_{gen}`.
"""

from __future__ import annotations

import re
import unicodedata

from app.i18n import N_, _
from app.products import senales_es
from app.products.base import ProductProfile, register
from app.products.canon import para_inteiro as _to_int
from app.products.canon import texto_comparavel as _texto

# generation -> (year, case mm, materials). Tabled because titanium and the
# 42/46 sizes only start at Series 10.
_SERIES: dict[int, tuple[int, tuple[int, ...], tuple[str, ...]]] = {
    10: (2024, (42, 46), ("aluminio", "titanio")),
    11: (2025, (42, 46), ("aluminio", "titanio")),
    12: (2026, (42, 46), ("aluminio", "titanio")),
}
# Ultra: generation -> year.
_ULTRA: dict[int, int] = {1: 2022, 2: 2023, 3: 2025}

_SERIES_MIN = 10  # Series 9 and earlier are out
_GERACAO_MAX_CONHECIDA = max(_SERIES)  # newer ones accepted by rule
_ULTRA_MAX_CONHECIDO = max(_ULTRA)
_CAIXA_BASE = 42  # smallest and cheapest
_MATERIAL_BASE = "aluminio"
# Year given to generations newer than the table.
_ANO_FUTURO = 2027

_PREFIXO = "watch"
_SERIE = "series"
_ULTRA_NOME = "ultra"


# Sentence punctuation only: hyphens and slashes occur inside model names ("Ultra-3").
_PAUSA_RX = re.compile(r"[.,;:!?\n\r•*]+")


def _texto_pausado(valor: str | None) -> str:
    """Like `_texto`, but sentence punctuation becomes a "|" barrier."""
    if not valor:
        return ""
    s = unicodedata.normalize("NFKD", str(valor).strip().lower())
    s = "".join(c for c in s if not unicodedata.combining(c))
    s = _PAUSA_RX.sub(" | ", s)
    s = re.sub(r"[^a-z0-9|]+", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def _linha_de(valor: str | None) -> str | None:
    """The AI's `linha` field -> "series", "ultra", "se" or None."""
    t = _texto(valor)
    if not t:
        return None
    if re.search(rf"\b{_ULTRA_NOME}\b", t):
        return _ULTRA_NOME
    # "series" does not match `\bse\b`
    if re.search(r"\bse\b", t):
        return "se"
    if re.search(r"\bseries?\b", t):
        return _SERIE
    return None


def _normalize_model(linha: str | None, geracao=None) -> str | None:
    """(line, generation) -> key, or None. A bare "Ultra" is the Ultra 1."""
    nome = _linha_de(linha)
    ger = _to_int(geracao)
    if nome == _ULTRA_NOME:
        ger = 1 if ger is None else ger
        return f"{_PREFIXO}_{_ULTRA_NOME}_{ger}" if ger >= 1 else None
    if nome == _SERIE:
        if ger is None or ger < _SERIES_MIN:
            return None
        return f"{_PREFIXO}_{_SERIE}_{ger}"
    return None


def _partes(model_key: str) -> tuple[str, int]:
    """Canonical key -> (line, generation)."""
    _pref, nome, ger = model_key.split("_", 2)
    return nome, int(ger)


def _e_ultra(model_key: str) -> bool:
    return model_key.startswith(f"{_PREFIXO}_{_ULTRA_NOME}_")


def _config(model_key: str) -> tuple[int, tuple[int, ...], tuple[str, ...]]:
    """(year, cases, materials). Future generations inherit from the newest one."""
    nome, ger = _partes(model_key)
    if nome == _ULTRA_NOME:
        return _ULTRA.get(ger, _ANO_FUTURO), (49,), ("titanio",)
    if ger in _SERIES:
        return _SERIES[ger]
    _ano, caixas, materiais = _SERIES[max(_SERIES)]
    return _ANO_FUTURO, caixas, materiais


def _unknown_spec(data: dict) -> str | None:
    """The line the catalog did not recognize."""
    bruto = str(data.get("linha") or "").strip()
    if not bruto or _texto(bruto) == "unknown":
        return None
    if _linha_de(bruto) is not None:
        return None
    return f"linha {bruto}"


def _build_keys(data: dict):
    """Extracted data -> (variant_key, fallback_key, assumed specs)."""
    model = _normalize_model(data.get("linha"), data.get("geracao"))
    if model is None:
        return None, None, []
    nome, _ger = _partes(model)
    # Ultra has a single configuration.
    if nome == _ULTRA_NOME:
        return model, model, []

    _ano, caixas, materiais = _config(model)
    assumed: list[str] = []
    # A size that generation does not sell is bad data and would create a phantom
    # variant.
    caixa = _to_int(data.get("caixa_mm"))
    if caixa not in caixas:
        caixa = _CAIXA_BASE if _CAIXA_BASE in caixas else min(caixas)
        assumed.append("caixa")
    material = _texto(data.get("material"))
    if material not in materiais:
        material = _MATERIAL_BASE if _MATERIAL_BASE in materiais else materiais[0]
        assumed.append("material")
    # GPS, the cheapest option, is the assumption.
    cell = "cell" if data.get("cellular") else "gps"
    if data.get("cellular") is None:
        assumed.append("conectividade")
    return f"{model}_{caixa}_{material}_{cell}", model, assumed


# Shown in notifications; keys stay ASCII.
_MATERIAL_HUMANO = {"aluminio": N_("alumínio"), "titanio": N_("titânio")}
_CONECTIVIDADE_HUMANA = {"gps": "GPS", "cell": "Cellular"}


def _nome(model_key: str) -> str:
    """Canonical model -> human name. The first Ultra has no number."""
    nome, ger = _partes(model_key)
    if nome == _ULTRA_NOME:
        return "Apple Watch Ultra" + (f" {ger}" if ger > 1 else "")
    return f"Apple Watch Series {ger}"


# Match the whole key shape, so an old or odd key stored in the database cannot
# raise inside a notification.
_CHAVE_RX = re.compile(
    rf"^{_PREFIXO}_({_SERIE}|{_ULTRA_NOME})_(\d+)(?:_(\d+)_([a-z]+)_(gps|cell))?$"
)


def _label(variant_key: str | None) -> str:
    """Human label of a variant or fallback key."""
    m = _CHAVE_RX.match(variant_key or "")
    if m is None:
        return _("Apple Watch nao identificado")
    linha, ger, caixa, material, conectividade = m.groups()
    nome = _nome(f"{_PREFIXO}_{linha}_{ger}")
    if caixa is None:
        return nome
    return (
        f"{nome} {caixa}mm "
        f"{_(_MATERIAL_HUMANO.get(material, material))} "
        f"{_CONECTIVIDADE_HUMANA.get(conectividade, conectividade)}"
    )


def _frase_modelos_reais(series=None, ultra=None) -> str:
    """Models with their years, for the prompt to affirm they exist."""
    series = _SERIES if series is None else series
    ultra = _ULTRA if ultra is None else ultra
    itens = [(f"Series {ger}", dados[0]) for ger, dados in sorted(series.items())]
    itens += [
        (_nome(f"{_PREFIXO}_{_ULTRA_NOME}_{ger}").removeprefix("Apple Watch "), ano)
        for ger, ano in sorted(ultra.items())
    ]
    return ", ".join(f"{nome} ({ano})" for nome, ano in itens)


# Batch models predate the newest watches and refuse them in bulk, so the prompt
# has to state that they exist.
_PROMPT_RULES = f"""\
- Os Apple Watch a seguir EXISTEM: {_frase_modelos_reais()}. A Apple lanca um por \
ano: Series ou Ultra maior que os listados e REAL, preencha normalmente e NAO \
recuse. NUNCA registre em `inconsistencies` que um deles nao existe.
- Os anuncios estao em ESPANHOL (Wallapop, Espanha).
- `is_target`: false para correas vendidas sozinhas, cargadores, clones \
(smartwatch generico) e outros smartwatches.
- `linha`: "series", "ultra" ou "se". `geracao`: o numero (10, 11, 2, 3...). \
Quando o titulo ou a descricao disser "Series 10", "Ultra 2" etc., PREENCHA \
`geracao` sempre. Se o anuncio disser so "Apple Watch" sem serie nem ano, OMITA \
os dois.
- ESCOPO: Series 10 em diante e todo Ultra. SE e Series 9 ou anterior: preencha \
com o que o anuncio diz e siga, o sistema decide.
- `caixa_mm`: 42, 46 ou 49, SO se o vendedor disser. `material`: "aluminio" ou \
"titanio", so com mencao explicita. `cellular`: true so com "celular"/"LTE"/"eSIM".
- SINAIS QUE DESVALORIZAM (em `defects`): pantalla rota/rajada, bateria degradada, \
bloqueo de activacion/icloud, no enciende, mojado (mesmo sendo resistente, se o \
vendedor declara dano por agua), "solo caja", "solo cambio", sin correa, sin \
cargador."""

_EXTRA_FIELDS = {
    "linha": {"type": "string", "enum": ["series", "ultra", "se", "unknown"]},
    "geracao": {"type": "integer"},
    "caixa_mm": {"type": "integer"},
    "material": {"type": "string", "enum": ["aluminio", "titanio", "unknown"]},
    "cellular": {"type": "boolean"},
}


# Corroboration: the variant key only uses specs backed by the seller's words;
# anything unproven falls to the cheapest configuration.

# "ultra" needs Apple context: other brands use it, and Spanish uses it as an adverb.
_CONTEXTO_ULTRA = rf"\b(?:apple|watch|aw)\s*{_ULTRA_NOME}"
# The Ultra line without a generation lets an unproven claim fall to Ultra 1.
_LINHA_ULTRA_RX = re.compile(_CONTEXTO_ULTRA + r"\b")


def _eco_alternativas(model_key: str) -> list[str]:
    """Spellings that prove the model. "Galaxy S10" must not corroborate a Series 10."""
    nome, ger = _partes(model_key)
    if nome == _ULTRA_NOME:
        # Apple context required
        alternativas = [rf"{_CONTEXTO_ULTRA}\s*{ger}"]
        if ger == 1:
            alternativas.append(_CONTEXTO_ULTRA)
        return alternativas
    return [rf"series?\s*{ger}", rf"watch\s*s?{ger}"]


def _eco_rx(model_key: str) -> re.Pattern[str]:
    return re.compile(r"\b(?:" + "|".join(_eco_alternativas(model_key)) + r")\b")


# Units showing a number was a price or quantity ("Ultra, 2 correas"). A block list,
# because sellers write free prose after the model.
_RUIDO_APOS_NUMERO = (
    r"(?!\s*(?:eur|euros?|pavos|gb|tb|dias?|semanas?|meses?|a[nñ]os?|ciclos?"
    r"|unidades?|piezas?|correas?|pulseras?|cargadores?|fotos?|esferas?|km|cm)\b)"
)

# Ultra generation named in the text. It overrides the AI, so it is strict:
# "segunda mano" means used, hence ordinals require "generación".
_ORDINAIS_ULTRA = {
    "primera": 1,
    "segunda": 2,
    "tercera": 3,
    "cuarta": 4,
    "quinta": 5,
    "sexta": 6,
    "septima": 7,
    "octava": 8,
    "novena": 9,
}
# Longest first, or "i" would match inside "iii".
_ROMANOS_ULTRA = {"viii": 8, "vii": 7, "iii": 3, "vi": 6, "iv": 4, "ii": 2, "v": 5, "i": 1}
_ULTRA_GERACAO_RX = re.compile(
    rf"{_CONTEXTO_ULTRA}\s*(?:gen(?:eracion)?\s*)?([1-9])\s*a?\b{_RUIDO_APOS_NUMERO}"
    rf"|{_CONTEXTO_ULTRA}\s*({'|'.join(_ORDINAIS_ULTRA)})\s*gen(?:eracion)?\b"
    rf"|{_CONTEXTO_ULTRA}\s*({'|'.join(_ROMANOS_ULTRA)})\b"
)


def _geracoes_ultra_no_texto(texto: str) -> set[int]:
    """Ultra generations named in the text, capped so noise cannot invent one."""
    achadas: set[int] = set()
    for numeral, ordinal, romano in _ULTRA_GERACAO_RX.findall(texto):
        if numeral:
            achadas.add(int(numeral))
        elif ordinal:
            achadas.add(_ORDINAIS_ULTRA[ordinal])
        else:
            achadas.add(_ROMANOS_ULTRA[romano])
    return {g for g in achadas if g <= _ULTRA_MAX_CONHECIDO + 1}


# All sizes ever sold, so the ambiguity guard recognizes an old strap size.
_CAIXAS_CONHECIDAS = (38, 40, 41, 42, 44, 45, 46, 49)


def _eco_caixa_rx(model_key: str, caixa: int) -> re.Pattern[str]:
    """Echo of one case size: "46mm" or the number right after the generation."""
    eco = "|".join(_eco_alternativas(model_key))
    return re.compile(rf"\b{caixa}\s*mm\b|\b(?:{eco})\s*{caixa}\b{_RUIDO_APOS_NUMERO}")


def _caixa_provada(model_key: str, caixa: int, texto: str) -> bool:
    """The text names that case size and no other (straps are sized in mm too)."""
    achadas = {c for c in _CAIXAS_CONHECIDAS if _eco_caixa_rx(model_key, c).search(texto)}
    return achadas == {caixa}


# Aluminum also needs an echo, so the dashboard does not call a written word
# "assumed".
_ECO_MATERIAL: dict[str, re.Pattern[str]] = {
    "aluminio": re.compile(r"\balumini?(?:o|um)\b"),
    "titanio": re.compile(r"\btitani(?:o|um)\b"),
}

# `e\s*sim` covers "esim" and "e-SIM".
_CELULAR_RX = re.compile(r"\b(?:celular|cellular|lte|e\s*sim)\b")
# Cellular negations are long ("no tiene la version con esim"), so allow up to
# six words. Over-negating is safe: it compares against the cheaper GPS median.
_CELULAR_NEGADO_RX = re.compile(
    r"\b(?:no|sin|ni|tampoco|jam[áa]s)\b(?:\s+\w+){0,6}?\s*"
    r"\b(?:celular|cellular|lte|e\s*sim)\b"
)
# "Solo GPS" denies cellular without any negation word.
_SO_GPS_RX = re.compile(
    r"\b(?:solo|solamente|unicamente)\s+(?:es\s+|la\s+|version\s+|modelo\s+)?gps\b"
    r"|\bversion\s+gps\b"
)


def _celular_negado(texto: str) -> bool:
    """The listing says it has no cellular."""
    return bool(_SO_GPS_RX.search(texto) or _CELULAR_NEGADO_RX.search(texto))


def _tem_celular(texto: str) -> bool:
    """The listing claims cellular and does not take it back."""
    return not _celular_negado(texto) and bool(_CELULAR_RX.search(texto))


# Series generation written by the seller, read from the paused text with the
# noise filter, so "apple watch 2 correas" is not Series 2.
_SERIES_NO_TEXTO_RX = re.compile(
    rf"\b(?:series?|watch\s*s?)\s*(\d{{1,2}})\b(?!\s*mm){_RUIDO_APOS_NUMERO}"
)
_SE_NO_TEXTO_RX = re.compile(r"\bwatch\s*se\b")


# The 46mm case only exists from Series 10 on, so it proves "10 or newer".
_GERACAO_DA_CAIXA_46 = min(g for g, (_ano, caixas, _mat) in _SERIES.items() if 46 in caixas)
_CAIXA_46_RX = re.compile(r"\b46\s*mm\b")
_OUTRA_CAIXA_RX = re.compile(r"\b(?:38|40|41|42|44|45|49)\s*mm\b")
# "correa de 46 mm" is about the strap.
_PULSEIRA_ANTES_RX = re.compile(r"(?:correa|pulsera|funda|protector|cristal)\b[^|]{0,20}$")


def _so_caixa_46(texto: str) -> bool:
    """The paused text names a 46mm case, and no other size or strap?"""
    m = _CAIXA_46_RX.search(texto)
    return (
        bool(m)
        and not _OUTRA_CAIXA_RX.search(texto)
        and not _PULSEIRA_ANTES_RX.search(texto[: m.start()])
    )


def _modelo_do_texto(linha, texto: str) -> tuple[str, int | None] | None:
    """(line, generation) from title and description, if they name a single model."""
    nome = _linha_de(linha)
    if nome == "se" or _SE_NO_TEXTO_RX.search(texto):
        return None
    series = {
        int(g)
        for g in _SERIES_NO_TEXTO_RX.findall(texto)
        if 1 <= int(g) <= _GERACAO_MAX_CONHECIDA + 1
    }
    ultra = bool(_LINHA_ULTRA_RX.search(texto))
    if len(series) == 1 and not ultra and nome in (None, _SERIE):
        return _SERIE, series.pop()
    if ultra and not series and nome in (None, _ULTRA_NOME):
        return _ULTRA_NOME, None
    if not series and not ultra and nome in (None, _SERIE) and _so_caixa_46(texto):
        return _SERIE, _GERACAO_DA_CAIXA_46
    return None


def _adotar_modelo_do_texto(eff: dict, ev: dict, inferido: tuple) -> str | None:
    """Take line and generation from the text. None means Series 9 or earlier."""
    eff["linha"], eff["geracao"] = inferido
    ev["geracao_do_texto"] = True
    return _normalize_model(*inferido)


def _ler_geracao_ultra(eff: dict, ev: dict, strong_pausado: str, weak_pausado: str) -> bool:
    """Take the Ultra generation from the text, if it names one."""
    # The Ultra generation in the text beats the AI: a bare "ultra" would otherwise
    # confirm Ultra 1 for an Ultra 3 and pollute the Ultra 1 median.
    gers_forte = _geracoes_ultra_no_texto(strong_pausado)
    gers = gers_forte or _geracoes_ultra_no_texto(weak_pausado)
    if not gers:
        return False
    ev["model"] = ev["geracao"] = "text" if gers_forte else "props"
    # if several are named, take the cheapest
    eff["geracao"] = min(gers)
    return True


def _confirmar_modelo(
    model: str, eff: dict, ev: dict, strong: str, weak: str, strong_pausado: str
) -> bool:
    """Look for an echo of the model. False means corroboration stops here."""
    # Order by strength of evidence: a full echo in either field beats any fallback.
    rx = _eco_rx(model)
    if rx.search(strong):
        ev["model"] = "text"
        return True
    if rx.search(weak):
        ev["model"] = "props"
        return True
    if _e_ultra(model):
        if _LINHA_ULTRA_RX.search(strong) or _LINHA_ULTRA_RX.search(weak):
            # Only the line echoes: fall back to Ultra 1, the cheapest.
            ev["model"] = "text" if _LINHA_ULTRA_RX.search(strong) else "props"
            eff["geracao"] = None
            ev["geracao"] = "none"
            return True
    else:
        # If the seller wrote a different single generation, the text wins.
        inferido = _modelo_do_texto(eff.get("linha"), strong_pausado)
        if inferido is not None:
            ev["model"] = "text"
            return _adotar_modelo_do_texto(eff, ev, inferido) is not None
    eff["linha"] = None  # no echo, no key
    ev["model"] = "none"
    return False


def _corroborar_caixa(
    data: dict, eff: dict, ev: dict, model: str, strong_pausado: str, tudo: str
) -> None:
    # only when the case itself gave the generation
    if (
        eff.get("geracao") == _GERACAO_DA_CAIXA_46
        and ev.get("geracao_do_texto")
        and not _SERIES_NO_TEXTO_RX.search(strong_pausado)
        and _so_caixa_46(strong_pausado)
        and data.get("caixa_mm") is None
    ):
        eff["caixa_mm"] = 46  # that case is also the variant
        ev["geracao_pela_caixa"] = True
    caixa = _to_int(data.get("caixa_mm"))
    if caixa is not None and not _caixa_provada(model, caixa, tudo):
        eff["caixa_mm"] = None  # `_build_keys` assumes the base case
        ev["caixa_mm"] = "none"


def _corroborar_material(data: dict, eff: dict, ev: dict, tudo: str) -> None:
    material = _texto(data.get("material"))
    if material in _ECO_MATERIAL and not _ECO_MATERIAL[material].search(tudo):
        eff["material"] = None  # `_build_keys` assumes aluminum
        ev["material"] = "none"


def _corroborar_celular(data: dict, eff: dict, ev: dict, tudo: str) -> None:
    # Denial is honored even if the AI left the field empty. Claiming cellular still
    # needs the AI field, as a bare mention would raise the median.
    if _celular_negado(tudo):
        eff["cellular"] = False  # stated by the seller, not assumed
        ev["cellular"] = "negado"
    elif data.get("cellular") and not _tem_celular(tudo):
        eff["cellular"] = None
        ev["cellular"] = "none"


def _corroborate(data: dict, strong: str, weak: str) -> tuple[dict, dict]:
    eff = dict(data)
    ev: dict = {}
    # Model and case echoes may cross punctuation; the Ultra generation may not.
    strong_pausado, weak_pausado = _texto_pausado(strong), _texto_pausado(weak)
    strong = _texto(strong)
    weak = _texto(weak)
    tudo = strong + " " + weak
    model = _normalize_model(data.get("linha"), data.get("geracao"))
    if model is None:
        # The AI often leaves the generation blank although the listing states it.
        inferido = _modelo_do_texto(data.get("linha"), strong_pausado)
        if inferido is None:
            return eff, ev
        model = _adotar_modelo_do_texto(eff, ev, inferido)
        if model is None:
            return eff, ev

    lido_do_texto = _e_ultra(model) and _ler_geracao_ultra(eff, ev, strong_pausado, weak_pausado)
    if not lido_do_texto and not _confirmar_modelo(model, eff, ev, strong, weak, strong_pausado):
        return eff, ev
    if ev.get("model") == "props":
        ev["confidence_cap"] = 0.4

    model = _normalize_model(eff.get("linha"), eff.get("geracao")) or model
    _corroborar_caixa(data, eff, ev, model, strong_pausado, tudo)
    _corroborar_material(data, eff, ev, tudo)
    _corroborar_celular(data, eff, ev, tudo)
    return eff, ev


# Out-of-scope model in the title. The `\b` keeps "SE" from matching
# "SEMINUEVO". Accepted cost: "apple watch 2 correas" reads as Series 2.
_TITULO_FORA_RX = re.compile(
    r"\bwatch\s*se\b"
    r"|\bseries\s*[1-9]\b(?!\d)"
    r"|\bwatch\s*(?:serie\s*)?[1-9]\b(?!\d)"
)
# An in-scope model in the title wins ("Series 10, cambio por 8").
_TITULO_DENTRO_RX = re.compile(r"\bseries\s*1[0-9]\b|\bultra\b|\bserie\s*1[0-9]\b")


# See `palavra_do_produto` in base.py. Covers common typos and line-only titles.
_PALAVRA_RX = re.compile(r"w[ha]*[rtc]+h|wacth|swach|\breloj\b|\bultra\b|\bseries?\s*\d")


def _out_of_scope(titulo: str | None) -> bool:
    """The title names only old models, so skip the detail request."""
    t = (titulo or "").lower()
    return bool(_TITULO_FORA_RX.search(t)) and not _TITULO_DENTRO_RX.search(t)


# Both Portuguese and Spanish negations, since the AI may answer in either.
_NEGACAO_DE_MODELO_RX = re.compile(
    r"n[ãa]?o\s+existe|inexistente|n[ãa]?o\s+(?:foi\s+|fue\s+)?lan[çcz]ad"
)
# Max distance between model and negation for it to be about the model.
_PERTO = 40


def _denied_spec(data: dict) -> str | None:
    """A catalog model the AI rejected as non-existent."""
    if data.get("is_target"):
        return None
    modelo = _normalize_model(data.get("linha"), data.get("geracao"))
    if modelo is None:
        return None
    alvo = _eco_rx(modelo)
    for item in data.get("inconsistencies") or []:
        texto = _texto(str(item))
        neg = _NEGACAO_DE_MODELO_RX.search(texto)
        if not neg:
            continue
        for m in alvo.finditer(texto):
            if min(abs(m.start() - neg.end()), abs(neg.start() - m.end())) <= _PERTO:
                return modelo
    return None


_GRAVE_RX = senales_es.GRAVE_RX

# Listed explicitly so a new shared flag does not change Watch scoring. No Face
# ID, back glass, camera or replaced-screen flags apply.
_FLAGS = (
    "icloud_bloqueado",
    # Cellular watches can be IMEI locked; the flag explains the zero.
    "imei_bloqueado",
    "no_enciende",
    "piezas",
    "mojado",
    "pantalla_rota",
    "bateria_degradada",
    "precintado_o_garantia",
)

_text_flags_compartilhados = senales_es.construir_text_flags(_FLAGS)

# Signals unique to this product: (flag, pattern, apply_negation_guard). No guard
# when the defect is the negation ("sin correa").
_SINAIS_WATCH: tuple[tuple[str, re.Pattern[str], bool], ...] = tuple(
    (nome, re.compile(padrao), guarda)
    for nome, padrao, guarda in (("sin_correa", r"sin\s*correa", False),)
)


def _text_flags(texto: str) -> list[str]:
    """Flags from the seller's full title and description."""
    t = (texto or "").lower()
    flags = _text_flags_compartilhados(t)
    for nome, rx, guarda in _SINAIS_WATCH:
        # avoid charging a flag twice
        if nome not in flags and senales_es.afirmado(rx, t, guarda):
            flags.append(nome)
    return flags


# Score points. A broken screen weighs more than on iPhone because the repair
# costs nearly as much as a used watch.
_PESOS: dict[str, int] = {
    "pantalla_rota": -10,
    "bateria_degradada": -6,
    "sin_correa": -2,
    "precintado_o_garantia": 3,
}


def _score_penalty(ext: dict) -> float:
    """Sum of the signals."""
    return float(sum(_PESOS.get(f, 0) for f in ext.get("flags") or []))


PROFILE = ProductProfile(
    key="watch",
    display_name="Apple Watch",
    noun="Apple Watch",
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
    # Used watches sell below the default floor.
    ref_price_floor_eur=60,
)

register(PROFILE)
