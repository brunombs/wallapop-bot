"""iPad profile. Key: {line}_{generation or chip}_{storage}_{wifi|cell}.

Screen size is left out: splitting would halve every sample.
"""

from __future__ import annotations

import re

from app.products import senales_es
from app.products.base import ProductProfile, register
from app.products.canon import negado_perto
from app.products.canon import para_inteiro as _to_int
from app.products.canon import texto_comparavel as _texto

# canonical model -> (year, base GB). Tabled because base storage follows no
# rule.
_MODELOS: dict[str, tuple[int, int]] = {
    "ipad_10": (2022, 64),
    "ipad_11": (2025, 128),
    "ipad_air_5": (2022, 64),  # M1
    "ipad_air_6": (2024, 128),  # M2
    "ipad_air_7": (2025, 128),  # M3
    "ipad_pro_m1": (2021, 128),
    "ipad_pro_m2": (2022, 128),
    "ipad_pro_m4": (2024, 256),
    "ipad_pro_m5": (2025, 256),
    "ipad_mini_7": (2024, 128),
}
# Minimum generation per line.
_MINIMOS = {"ipad": 10, "ipad_air": 5, "ipad_mini": 7}
# Pro is cut by chip. M3 never shipped on iPad Pro but is accepted.
_PRO_CHIPS_MIN = 1
_AIR_CHIP_ALIAS = {"m1": 5, "m2": 6, "m3": 7}  # "iPad Air M2" -> ipad_air_6
# Pro with a year but no chip. Other years are the out-of-scope A-series.
_ANO_PARA_CHIP_PRO = {2021: "m1", 2022: "m2", 2024: "m4", 2025: "m5"}
_STORAGES = (64, 128, 256, 512, 1024, 2048)
# Year given to models newer than the table.
_ANO_FUTURO = 2026

# Air numbering follows the chip (M1 = Air 5), so future chips are derived.
_AIR_CHIP_OFFSET = min(_AIR_CHIP_ALIAS.values()) - min(int(c[1:]) for c in _AIR_CHIP_ALIAS)

# Spanish ordinals, already without accents.
_ORDINAIS = {
    "primera": 1,
    "segunda": 2,
    "tercera": 3,
    "cuarta": 4,
    "quinta": 5,
    "sexta": 6,
    "septima": 7,
    "octava": 8,
    "novena": 9,
    "decima": 10,
    "undecima": 11,
    "decimoprimera": 11,
    "duodecima": 12,
    "decimosegunda": 12,
}

# "mini" before "pro": the mini 7 has an A17 Pro chip.
_LINHAS = (("mini", "ipad_mini"), ("air", "ipad_air"), ("pro", "ipad_pro"))

_CHIP_RX = re.compile(r"\bm([1-9]\d?)\b")
_ANO_RX = re.compile(r"\b(20\d{2})\b")
# "m4" and "2021" do not match for lack of a word boundary.
_GERACAO_RX = re.compile(r"\b(\d{1,2})\s*a?\b")
# Inches and storage would be read as a generation ("Air 11 pulgadas", "Air 11\"").
_POLEGADAS_ASPA_RX = re.compile(r"\b\d{1,2}(?:[.,]\d)?\s*(?:\"|″|''|”)")
_RUIDO_NUMERICO_RX = re.compile(
    r"\b\d{1,2}(?:\s+\d)?\s*(?:pulgadas?|pulg|inch(?:es)?)\b"
    r"|\b\d{2,4}\s*gb\b|\b\d\s*tb\b"
)


def _limpar(t: str) -> str:
    """Strip numeric noise and turn spelled-out ordinals into numbers."""
    t = _RUIDO_NUMERICO_RX.sub(" ", t)
    for palavra in sorted(_ORDINAIS, key=len, reverse=True):
        t = re.sub(rf"\b{palavra}\b", str(_ORDINAIS[palavra]), t)
    return t


def _parse_modelo(model: str | None) -> tuple[str, int | str | None] | None:
    """Text -> (line, generation or chip) without judging scope, or None if not an iPad."""
    bruto = (model or "").strip()
    if len(bruto) >= 2 and bruto[0] == bruto[-1] and bruto[0] in "\"'":
        bruto = bruto[1:-1]
    t = _limpar(_texto(_POLEGADAS_ASPA_RX.sub(" ", bruto)))
    if not t:
        return None
    if not re.search(r"\bipad\b", t) and not re.match(r"^(air|mini|pro)\b", t):
        return None

    linha = "ipad"
    for palavra, nome in _LINHAS:
        if re.search(rf"\b{palavra}\b", t):
            linha = nome
            break

    chip = _CHIP_RX.search(t)
    geracao = _GERACAO_RX.search(t)
    ano = _ANO_RX.search(t)

    if linha == "ipad_pro":
        # The chip beats the year ("Pro M4 2022" is a seller mistake).
        if chip:
            return linha, f"m{int(chip.group(1))}"
        if ano:
            return linha, _ANO_PARA_CHIP_PRO.get(int(ano.group(1)))
        return linha, None
    if linha == "ipad_air" and chip:
        # Chip alias first: a bare number in an Air title is often the screen size.
        n = int(chip.group(1))
        return linha, _AIR_CHIP_ALIAS.get(f"m{n}", n + _AIR_CHIP_OFFSET)
    if geracao:
        return linha, int(geracao.group(1))
    return linha, None


def _normalize_model(model: str | None) -> str | None:
    """Listing text -> canonical key, or None when out of scope."""
    par = _parse_modelo(model)
    if par is None:
        return None
    linha, valor = par
    if valor is None:
        return None
    if linha == "ipad_pro":
        return f"ipad_pro_{valor}" if int(str(valor)[1:]) >= _PRO_CHIPS_MIN else None
    return f"{linha}_{valor}" if int(valor) >= _MINIMOS[linha] else None


def _linha_de(model_key: str) -> str:
    for linha in ("ipad_air", "ipad_pro", "ipad_mini"):
        if model_key.startswith(linha + "_"):
            return linha
    return "ipad"


def _ordem(model_key: str) -> int | None:
    """Sort number of the line: generation, or chip number for Pro."""
    sufixo = model_key[len(_linha_de(model_key)) + 1 :]
    if sufixo.startswith("m"):
        sufixo = sufixo[1:]
    return int(sufixo) if sufixo.isdigit() else None


def _ano_e_base(model_key: str) -> tuple[int, int] | None:
    """(year, base storage). Compared by number, since "m10" sorts before "m5"."""
    if model_key in _MODELOS:
        return _MODELOS[model_key]
    linha = _linha_de(model_key)
    n = _ordem(model_key)
    if n is None or n < _MINIMOS.get(linha, _PRO_CHIPS_MIN):
        return None  # below the cut
    conhecidos = [k for k in _MODELOS if _linha_de(k) == linha]
    if not conhecidos:
        return None
    ultimo = max(conhecidos, key=lambda k: _ordem(k) or 0)
    return _ANO_FUTURO, _MODELOS[ultimo][1]


def _base_storage(model_key: str) -> int | None:
    """Factory base storage, assumed when the listing gives none (worst case)."""
    par = _ano_e_base(model_key)
    return par[1] if par else None


def _snap_storage(gb: int | None) -> int | None:
    if not gb:
        return None
    return min(_STORAGES, key=lambda s: abs(s - gb))


def _unknown_spec(data: dict) -> str | None:
    """The model the catalog did not recognize; old iPads stay silent."""
    bruto = (data.get("model") or "").strip()
    if not bruto:
        return None
    if _normalize_model(bruto) is not None:
        return None
    if _parse_modelo(bruto) is not None:
        return None
    return f"modelo {bruto}"


def _build_keys(data: dict):
    """Extracted data -> (variant_key, fallback_key, assumed specs)."""
    model = _normalize_model(data.get("model"))
    if model is None:
        return None, None, []
    assumed: list[str] = []
    storage = _snap_storage(_to_int(data.get("storage_gb")))
    base = _base_storage(model)
    # Storage below the model's base is bad data and would create a phantom variant.
    # Above it, it may be a configuration not yet known.
    if storage is None or (base and storage < base):
        storage, assumed = base, ["capacidade"]
    # WiFi, the cheapest option, is the assumption.
    cell = "cell" if data.get("cellular") else "wifi"
    if data.get("cellular") is None:
        assumed = assumed + ["conectividade"]
    return f"{model}_{storage}_{cell}", model, assumed


def _chip_do_air(geracao: int) -> str | None:
    """Air 6 -> "M2", for the label and the corroboration echo."""
    for chip, gen in _AIR_CHIP_ALIAS.items():
        if gen == geracao:
            return chip.upper()
    n = geracao - _AIR_CHIP_OFFSET
    return f"M{n}" if n >= 1 else None


def _nome(model_key: str, com_parenteses: bool = False) -> str:
    """Canonical model -> human name."""
    linha = _linha_de(model_key)
    sufixo = model_key[len(linha) + 1 :]
    if linha == "ipad_pro":
        return f"iPad Pro {sufixo.upper()}"
    if linha == "ipad_mini":
        return f"iPad mini {sufixo}"  # Apple writes "mini" in lowercase
    if linha == "ipad_air":
        chip = _chip_do_air(int(sufixo))
        if not chip:
            return f"iPad Air {sufixo}"
        if com_parenteses:
            return f"iPad Air {sufixo} ({chip})"
        return f"iPad Air {sufixo} {chip}"
    return f"iPad {sufixo}"


def _label(variant_key: str | None) -> str:
    """Human label of the variant for notifications."""
    if not variant_key:
        return "iPad nao identificado"
    parts = variant_key.split("_")
    cell = ""
    if parts[-1] in ("wifi", "cell"):
        cell = " WiFi" if parts[-1] == "wifi" else " Cellular"
        parts = parts[:-1]
    # The last part is storage only if it is a real size; in "ipad_10" it is the
    # model.
    storage = None
    if len(parts) > 1 and parts[-1].isdigit() and int(parts[-1]) in _STORAGES:
        storage = int(parts[-1])
        parts = parts[:-1]
    nome = _nome("_".join(parts), com_parenteses=True)
    if storage:
        nome += f" {storage}GB"
    return nome + cell


def _frase_modelos_reais(modelos=None) -> str:
    """Models with their years, for the prompt to affirm they exist."""
    modelos = _MODELOS if modelos is None else modelos
    itens = [(_nome(chave), ano) for chave, (ano, _base) in modelos.items()]
    itens.sort(key=lambda item: (item[1], item[0]))
    return ", ".join(f"{nome} ({ano})" for nome, ano in itens)


# Batch models predate the newest iPads and refuse them in bulk, so the prompt
# has to state that they exist.
_PROMPT_RULES = f"""\
- Os iPads a seguir EXISTEM de verdade, com o ano entre parenteses: \
{_frase_modelos_reais()}. NUNCA registre em `inconsistencies` que um deles nao \
existe ou que o ano e futuro. A Apple lanca iPad novo com frequencia: geracao ou \
chip maior que os listados e REAL, preencha normalmente e NAO recuse.
- Os anuncios estao em ESPANHOL (Wallapop, Espanha).
- `is_target`: false para acessorios (funda, teclado, pencil vendido sozinho), \
pecas, tablets Android ou clones.
- `model`: linha + geracao ou chip, canonico: ipad_10, ipad_11, ipad_air_5, \
ipad_air_6, ipad_pro_m1, ipad_pro_m4, ipad_mini_7. "iPad Air M2" e ipad_air_6; \
"iPad Pro 2021" e ipad_pro_m1. Se o anuncio disser so "iPad" sem geracao, ano nem \
chip, OMITA o campo (nao chute a geracao).
- ESCOPO: base a partir da 10a geracao, Air a partir do 5 (M1), Pro a partir do \
M1 (2021), mini a partir do 7. Para os anteriores, preencha `model` com o que o \
anuncio diz e siga: o sistema decide.
- `storage_gb`: 64, 128, 256, 512, 1024, 2048. So o que o vendedor DIZ; omita sem \
eco. `cellular`: true SO se o anuncio citar "celular"/"5G"/"LTE"/"SIM"; omita se \
nao citar.
- SINAIS QUE DESVALORIZAM (em `defects`, com a palavra do vendedor): pantalla \
rota/rajada, pantalla no original, no enciende, icloud/bloqueo de activacion, \
bateria degradada, mojado, para piezas, "solo caja", "solo cambio", pencil ou \
teclado prometido no titulo mas ausente."""

_EXTRA_FIELDS = {
    "model": {"type": "string"},
    "storage_gb": {"type": "integer"},
    "cellular": {"type": "boolean"},
    # Extracted but kept out of the key (see the module docstring).
    "screen_inches": {"type": "number"},
    "tela": {
        "type": "string",
        "enum": [
            "ok",
            "arranhada",
            "danificada",
            "trocada_terceiros",
            "trocada_apple",
            "desconhecido",
        ],
    },
    "bloqueado": {"type": "boolean"},
}


# Corroboration: only specs backed by the seller reach the key; the rest fall to base.

_CELULAR_RX = re.compile(r"\b(?:celular|cellular|5g|lte|sim)\b")

# Cellular negations are long ("no tiene ranura para tarjeta sim"), so allow six words.
_CELULAR_NEGADO_RX = re.compile(
    r"\b(?:no|sin|ni|tampoco|jam[áa]s)\b(?:\s+\w+){0,6}?\s*"
    r"\b(?:celular|cellular|5g|lte|sim)\b"
)
# "Solo WiFi" denies cellular without any negation word.
_SO_WIFI_RX = re.compile(
    r"\b(?:solo|solamente|unicamente)\s+(?:es\s+|la\s+|version\s+|modelo\s+)?wifi\b"
    r"|\bversion\s+wifi\b"
)


def _tem_celular(texto: str) -> bool:
    """The listing claims cellular and does not take it back."""
    if _SO_WIFI_RX.search(texto) or _CELULAR_NEGADO_RX.search(texto):
        return False
    return bool(_CELULAR_RX.search(texto))


def _eco_rx(model_key: str) -> re.Pattern[str]:
    """Spellings that prove the model in the seller's text (normalized by `_texto`)."""
    linha = _linha_de(model_key)
    sufixo = model_key[len(linha) + 1 :]
    if linha == "ipad_pro":
        alternativas = [rf"pro[\s\-]*{sufixo}", sufixo]
        # The year also proves the Pro chip, or "iPad Pro 2021" would lose its key.
        alternativas += [str(ano) for ano, chip in _ANO_PARA_CHIP_PRO.items() if chip == sufixo]
    elif linha == "ipad":
        alternativas = [rf"{sufixo}a?"]
        alternativas += [p for p, n in _ORDINAIS.items() if str(n) == sufixo]
    else:
        nome = "air" if linha == "ipad_air" else "mini"
        alternativas = [rf"{nome}[\s\-]*{sufixo}a?"]
        chip = _chip_do_air(int(sufixo)) if linha == "ipad_air" else None
        if chip:
            alternativas.append(rf"{nome}[\s\-]*{chip.lower()}")
    return re.compile(r"\b(?:" + "|".join(alternativas) + r")\b")


def _corroborate(data: dict, strong: str, weak: str) -> tuple[dict, dict]:
    eff = dict(data)
    ev: dict = {}
    strong = _texto(strong)
    weak = _texto(weak)
    model = _normalize_model(data.get("model"))
    if model is not None:
        rx = _eco_rx(model)
        if rx.search(strong):
            ev["model"] = "text"
        elif rx.search(weak):
            ev["model"] = "props"
            ev["confidence_cap"] = 0.4
        else:
            eff["model"] = None
            ev["model"] = "none"
    gb = _to_int(data.get("storage_gb"))
    # 2048 is written as "2 tb", and the LLM returns 2000 or 500, so look for both
    # the raw and the snapped value.
    degraus = {v for v in (gb, _snap_storage(gb)) if v}
    if gb is not None and not any(
        re.search(rf"\b{v}\s*gb?\b", strong + " " + weak)
        or (v in (1024, 2048) and re.search(rf"\b{v // 1024}\s*tb\b", strong))
        for v in degraus
    ):
        eff["storage_gb"] = None  # `_build_keys` assumes the base
        ev["storage_gb"] = "none"
    # Cellular costs more, so it needs the seller's word; otherwise assume WiFi.
    if data.get("cellular") and not _tem_celular(strong + " " + weak):
        eff["cellular"] = None
        ev["cellular"] = "none"
    return eff, ev


# Out-of-scope model in the title: not worth the detail request.
_TITULO_FORA_RX = re.compile(
    r"\bipad\s*(?:[1-9])\b(?!\d)"
    r"|\bipad\s*(?:2017|2018|2019|2020|2021)\b"
    r"|\bipad\s*air\s*[1-4]\b"
    r"|\bipad\s*mini\s*[1-6]\b"
)
# An in-scope model in the title wins ("Air 6, cambio por Air 4").
_TITULO_DENTRO_RX = re.compile(
    r"\bipad\s*1[0-9]\b|\bair\s*[5-9]\b|\bair\s*m[1-9]\b"
    r"|\bpro\s*m[1-9]\b|\bmini\s*[7-9]\b|\bm[1-9]\b"
)


# See `palavra_do_produto` in base.py.
_PALAVRA_RX = re.compile(r"i\s*-?\s*pad|\bipda\b")


def _out_of_scope(titulo: str | None) -> bool:
    """The title names only old models, so skip the detail request."""
    t = (titulo or "").lower()
    return bool(_TITULO_FORA_RX.search(t)) and not _TITULO_DENTRO_RX.search(t)


def _denied_spec(data: dict) -> str | None:
    """A catalog model the AI rejected as non-existent."""
    if data.get("is_target"):
        return None
    modelo = _normalize_model(data.get("model"))
    if modelo is None:
        return None
    alvo = _eco_rx(modelo)
    for item in data.get("inconsistencies") or []:
        texto = _texto(str(item))
        for m in alvo.finditer(texto):
            if negado_perto(texto, m.start(), m.end()):
                return modelo
    return None


# No `face_id_inoperante` (only Pro has Face ID) and no `trasera_rota` (aluminum
# back dents instead of cracking).
_FLAGS = (
    "icloud_bloqueado",
    # Cellular iPads can be IMEI locked; the flag explains the zero on the dashboard.
    "imei_bloqueado",
    "no_enciende",
    "piezas",
    "mojado",
    "pantalla_cambiada",
    "pantalla_rota",
    "camara_o_audio",
    "bateria_cambiada",
    "precintado_o_garantia",
)

_GRAVE_RX = senales_es.GRAVE_RX
_text_flags = senales_es.construir_text_flags(_FLAGS)

# Score points. Unlike iPhone, a broken screen weighs more than a replaced one,
# because iPad screens are expensive. Serious flags already zero the score.
_PESOS: dict[str, int] = {
    "pantalla_rota": -10,
    "pantalla_cambiada": -8,
    "camara_o_audio": -5,
    "bateria_cambiada": -4,
    "precintado_o_garantia": 3,
}


def _score_penalty(ext: dict) -> float:
    """Sum of the signals. Battery health is not used: iPad listings rarely give it."""
    return float(sum(_PESOS.get(f, 0) for f in ext.get("flags") or []))


PROFILE = ProductProfile(
    key="ipad",
    display_name="iPad",
    noun="iPad",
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
    spec_props=("brand", "model", "storage_capacity", "condition"),
    # Used iPads are cheaper; this only filters symbolic prices.
    ref_price_floor_eur=60,
)

register(PROFILE)
