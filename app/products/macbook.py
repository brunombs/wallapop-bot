"""MacBook profile, Apple Silicon only. A cracked screen condemns it, unlike iPhone."""

from __future__ import annotations

import re

from app.products.base import ProductProfile, register
from app.products.canon import negado_perto
from app.products.canon import para_inteiro as _to_int

FAMILIES = {"air", "pro", "macbook", "neo"}  # "macbook" = 12" or unidentified

# M1 Ultra is absent: no laptop ever shipped with it.
APPLE_CHIPS = {
    "m1",
    "m1_pro",
    "m1_max",
    "m2",
    "m2_pro",
    "m2_max",
    "m3",
    "m3_pro",
    "m3_max",
    "m4",
    "m4_pro",
    "m4_max",
    "m5",
    "m5_pro",
    "m5_max",
    "a18_pro",  # MacBook Neo
}

# Only the Neo uses A18, and corroboration may degrade "a18_pro" to "a18".
_CHIP_ALIASES = {"a18": "a18_pro", "a18pro": "a18_pro"}

# The chip fixes the generation, so the year does not depend on the seller.
CHIP_YEAR = {
    "m1": 2020,
    "m1_pro": 2021,
    "m1_max": 2021,
    "m2": 2022,
    "m2_pro": 2023,
    "m2_max": 2023,
    "m3": 2023,
    "m3_pro": 2023,
    "m3_max": 2023,
    "m4": 2024,
    "m4_pro": 2024,
    "m4_max": 2024,
    "m5": 2025,
    "m5_pro": 2026,
    "m5_max": 2026,
    "a18_pro": 2026,
}

# RAM and SSD actually sold per chip, to reject impossible values. Chips not
# listed (future ones) are accepted.
CHIP_CONFIGS = {
    "m1": ({8, 16}, {256, 512, 1024, 2048}),
    "m1_pro": ({16, 32}, {512, 1024, 2048, 4096, 8192}),
    "m1_max": ({32, 64}, {512, 1024, 2048, 4096, 8192}),
    "m2": ({8, 16, 24}, {256, 512, 1024, 2048}),
    "m2_pro": ({16, 32}, {512, 1024, 2048, 4096, 8192}),
    "m2_max": ({32, 64, 96}, {1024, 2048, 4096, 8192}),
    "m3": ({8, 16, 24}, {256, 512, 1024, 2048}),
    "m3_pro": ({18, 36}, {512, 1024, 2048, 4096}),
    "m3_max": ({36, 48, 64, 96, 128}, {512, 1024, 2048, 4096, 8192}),
    "m4": ({16, 24, 32}, {256, 512, 1024, 2048}),
    "m4_pro": ({24, 48}, {512, 1024, 2048, 4096}),
    "m4_max": ({36, 48, 64, 128}, {1024, 2048, 4096, 8192}),
    "m5": ({16, 24, 32}, {512, 1024, 2048, 4096}),
    "m5_pro": ({24, 48, 64}, {1024, 2048, 4096}),
    "m5_max": ({36, 48, 64, 128}, {2048, 4096, 8192}),
    "a18_pro": ({8}, {256, 512}),
}

# Base (RAM, SSD) assumed when the listing gives none. Each must exist in
# CHIP_CONFIGS (tested): a wrong base fabricates a whole variant.
_BASE_CONFIG = {
    "m1": (8, 256),
    "m2": (8, 256),
    "m3": (8, 256),
    "m4": (16, 256),
    "m5": (16, 512),
    "m1_pro": (16, 512),
    "m2_pro": (16, 512),
    "m3_pro": (18, 512),
    "m4_pro": (24, 512),
    "m5_pro": (24, 1024),
    "m1_max": (32, 512),
    "m2_max": (32, 1024),
    "m3_max": (36, 1024),
    "m4_max": (36, 1024),
    "m5_max": (36, 2048),
    "a18_pro": (8, 256),
}

# Screen sizes actually sold; also used to reject junk.
_POLEGADAS = (12, 13, 14, 15, 16)

# Assumed size per family, the cheapest one.
_BASE_POLEGADA = {"air": 13, "pro": 14, "macbook": 12, "neo": 13}

_SSD_SOLO = {128, 256, 512, 1024, 2048, 4096, 8192}


def polegadas_validas(family: str | None, chip: str | None) -> tuple[int, ...] | None:
    """Screen sizes sold for that chip and family, smallest first, or None if unknown."""
    fam = (family or "").strip().lower()
    c = normalize_chip(chip)
    if c in (None, "intel"):
        return None
    if fam == "neo":
        return (13,)
    if fam == "macbook":
        return (12,)
    if c.endswith(("_pro", "_max")):
        return (14, 16)
    if fam == "air":
        return (13,) if c == "m1" else (13, 15)
    if fam == "pro":
        if c in ("m1", "m2"):
            return (13,)
        if c in ("m3", "m4", "m5"):
            return (14,)
    return None


# Screen size written by the seller: with an inch mark or right after the model
# name, so "16GB" and "iPhone 14" do not match.
_POL_MARCA = (
    r"(?:\s*(?:\"|”|“|''|'|’|´|&#34;)|\s*(?:pulgadas?|pulg\b|inch(?:es)?\b"
    r"|in\b|pol(?:egadas)?\b))"
)
_POL_TEXTO_RX = re.compile(
    rf"\b(1[2-6])(?:[.,]\d)?{_POL_MARCA}"
    r"|\bmac\s*book\s+(?:pro|air)\s*\(?(1[2-6])(?:[.,]\d)?\)?(?!\s*(?:gb|g\b|tb|/|\d))"
    # lone number in parentheses: "(14)"
    r"|\(\s*(1[2-6])(?:[.,]\d)?\s*\)"
)


# "14 o 16 pulgadas" (shop listing for the whole line) decides nothing.
_POL_ALTERNATIVA_RX = re.compile(rf"\b1[2-6]\s*(?:o|y|ó|/|-)\s*1[2-6](?:[.,]\d)?{_POL_MARCA}")


def polegada_do_texto(texto: str) -> int | None:
    """Screen size stated in the text, or None if absent or two different ones."""
    texto = (texto or "").lower()
    if _POL_ALTERNATIVA_RX.search(texto):
        return None
    achadas = {int(next(g for g in grupos if g)) for grupos in _POL_TEXTO_RX.findall(texto)}
    return achadas.pop() if len(achadas) == 1 else None


# Future M chips are accepted by rule.
_M_FUTURO_RX = re.compile(r"^m([6-9]|\d{2})(?:_(pro|max))?$")
_GERACAO_MAX_CONHECIDA = 5


def normalize_chip(chip: str | None) -> str | None:
    """Free-form text -> canonical chip, "intel", or None. "intel" never builds a key."""
    if not chip:
        return None
    c = chip.strip().lower().replace(" ", "_").replace("-", "_")
    c = c.removeprefix("apple_")
    c = _CHIP_ALIASES.get(c, c)
    if c in APPLE_CHIPS:
        return c
    if _M_FUTURO_RX.match(c):
        return c
    if c.startswith(("intel", "i3", "i5", "i7", "i9", "core")):
        return "intel"
    return None


def base_config(chip: str | None) -> tuple[int, int]:
    """Base (RAM, SSD) of the chip; a future one inherits from its predecessor."""
    if chip in _BASE_CONFIG:
        return _BASE_CONFIG[chip]
    m = _M_FUTURO_RX.match(chip or "")
    sufixo = f"_{m.group(2)}" if m and m.group(2) else ""
    return _BASE_CONFIG[f"m{_GERACAO_MAX_CONHECIDA}{sufixo}"]


def familia_valida(chip: str | None, family: str | None) -> bool:
    """Pro/Max only in MacBook Pro, A18 Pro only in Neo, Ultra in no laptop."""
    if not chip or not family:
        return True
    if chip.endswith("_ultra"):
        return False
    if chip == "a18_pro" or family == "neo":
        return chip == "a18_pro" and family == "neo"
    if chip.endswith(("_pro", "_max")):
        return family == "pro"
    return True


def config_valida(chip: str | None, ram_gb: int | None, ssd_gb: int | None) -> tuple[bool, bool]:
    """(ram_ok, ssd_ok). None or an untabled chip counts as valid."""
    tabela = CHIP_CONFIGS.get(chip or "")
    if tabela is None:
        return True, True
    rams, ssds = tabela
    return (ram_gb is None or ram_gb in rams), (ssd_gb is None or ssd_gb in ssds)


def _snap_polegada(valor) -> int | None:
    """Stated size -> real step, or None if absurd."""
    n = _to_int(valor)
    if n is None:
        return None
    mais_perto = min(_POLEGADAS, key=lambda p: abs(p - n))
    return mais_perto if abs(mais_perto - n) <= 1 else None


def build_variant_key(
    family: str | None,
    chip: str | None,
    ram_gb: int | None,
    ssd_gb: int | None,
    screen_inches=None,
) -> tuple[str | None, list[str]]:
    """Canonical key and assumed specs: {family}_{chip}_{size}pol_{ram}_{ssd}.

    An assumed size is not reported: it would cost score on nearly every listing.
    """
    fam = (family or "").strip().lower()
    if fam not in FAMILIES:
        return None, []
    c = normalize_chip(chip)
    if c is None or c == "intel":
        return None, []
    ram_gb, ssd_gb = _to_int(ram_gb), _to_int(ssd_gb)

    assumed: list[str] = []
    b_ram, b_ssd = base_config(c)
    if not ram_gb:
        ram_gb = b_ram
        assumed.append("RAM")
    if not ssd_gb:
        ssd_gb = b_ssd
        assumed.append("armazenamento")
    pol = _snap_polegada(screen_inches)
    validas = polegadas_validas(fam, c)
    if validas and pol not in validas:
        # A size that chip never had is bad data: use its smallest one.
        pol = validas[0]
    pol = pol or _BASE_POLEGADA.get(fam, 13)
    return f"{fam}_{c}_{pol}pol_{ram_gb}_{ssd_gb}", assumed


def build_fallback_key(family: str | None, chip: str | None) -> str | None:
    """Broad key (no RAM/SSD) for when exact comparables are scarce."""
    fam = (family or "").strip().lower()
    if fam not in FAMILIES:
        return None
    c = normalize_chip(chip)
    if c is None or c == "intel":
        return None
    return f"{fam}_{c}"


def is_ambiguous(variant_key: str | None) -> bool:
    """Always False: Apple Silicon has no ambiguous variant."""
    return False


def variant_label(variant_key: str | None) -> str:
    """Human label of the variant for notifications."""
    if not variant_key:
        return "modelo nao identificado"
    parts = variant_key.split("_")
    fam = {
        "air": "MacBook Air",
        "pro": "MacBook Pro",
        "macbook": "MacBook",
        "neo": "MacBook Neo",
    }.get(parts[0], "MacBook")
    rest = parts[1:]
    label = fam
    pol = None
    if rest:
        chip_key = rest[0]
        label += f" {rest[0].upper()}"
        rest = rest[1:]
        # rejoin the chip suffix ("m1", "pro")
        if rest and rest[0] in ("pro", "max"):
            chip_key = f"{chip_key}_{rest[0]}"
            label += f" {rest[0].capitalize()}"
            rest = rest[1:]
        # size follows the chip in the key
        if rest and rest[0].endswith("pol"):
            pol = rest[0].removesuffix("pol")
            rest = rest[1:]
        # future chips have no year
        year = CHIP_YEAR.get(chip_key)
        if year:
            label += f" ({year})"
    if pol:
        label += f' {pol}"'
    if len(rest) >= 2:
        label += f" {rest[0]}GB/{rest[1]}GB"
    return label


def _chip_humano(chip: str) -> str:
    """m5_pro -> "M5 Pro"."""
    return " ".join(p.capitalize() if len(p) > 2 else p.upper() for p in chip.split("_"))


def _frase_chips_reais(chips=None, anos=None) -> str:
    """Catalog chips with years. A missing year raises KeyError."""
    chips = APPLE_CHIPS if chips is None else chips
    anos = CHIP_YEAR if anos is None else anos
    return ", ".join(
        f"{_chip_humano(c)} ({anos[c]})" for c in sorted(chips, key=lambda c: (anos[c], c))
    )


# Batch models predate recent chips and refuse them in bulk, so the prompt has to
# state that they exist.
_PROMPT_RULES = f"""\
- Os chips Apple a seguir EXISTEM de verdade, com o ano de lancamento entre \
parenteses: {_frase_chips_reais()}. Anuncio que cita qualquer um deles NAO e clone, \
NAO e fraude e NAO e produto inexistente. NUNCA registre em `inconsistencies` que um \
desses chips nao existe ou que o ano e futuro: se o resto bate com um MacBook da \
Apple, `is_target` true.
- A Apple lanca chip novo todo ano. Se o anuncio citar um chip M maior que os \
listados (por exemplo M{_GERACAO_MAX_CONHECIDA + 1}), ele e REAL e voce apenas nao \
o conhece: preencha `chip` normalmente e NAO recuse o anuncio.
- O **MacBook Neo e um MacBook da Apple de verdade** (marco de 2026, 13", chip \
A18 Pro, modelo de entrada): `is_target` true, family "neo".
- Os anuncios estao em ESPANHOL (Wallapop, Espanha).
- `is_target`: false para acessorios, pecas avulsas, clones, ou quando nao for um \
MacBook da Apple.
- `chip`: um de m1|m2|m3|m4|m5 (com sufixo _pro/_max quando for o caso, ex: m1_pro), \
"a18_pro" para o Neo, ou "intel" para Macs com processador Intel. Omita se nao souber.
- ESCOPO: so interessam MacBook com Apple Silicon (M1 em diante e o Neo). MacBook \
Intel (i5/i7, "Core", anos 2006 a 2020): preencha `chip` com "intel" e siga \
normalmente, o sistema decide o que fazer com eles.
- Para RAM e ARMAZENAMENTO: prefira o que o vendedor DIZ no titulo/descricao. Os \
campos estruturados do Wallapop sao preenchidos pelo vendedor e PODEM estar errados.
- Se a RAM ou o SSD for impossivel para o chip identificado (ex: "MacBook Air M1" \
com 64 GB de RAM, sendo que o M1 so teve 8 ou 16), NAO copie o numero: se o texto \
confirma o chip, omita a memoria; se o chip so aparece no campo estruturado e o \
texto sugere Intel (i5/i7, ano ate 2020, "Core"), o CHIP e que esta errado, \
prefira "intel" e registre em `inconsistencies`.
- ATENCAO ao caso comum de ERRO: campo estruturado diz um chip VALIOSO (M1/M2/M3...) \
mas o TITULO e a DESCRICAO nao confirmam (titulo generico "MacBook Air 13"). Use \
`confidence` baixa (<= 0.4), registre em `inconsistencies`, e se houver qualquer \
pista de Intel prefira "intel".
- "10-core CPU"/"8 nucleos GPU" e como a Apple descreve o Apple Silicon: isso NAO \
e sinal de Intel Core.
- `family`: "air" ou "pro" quando identificavel; "neo" para o Neo; "MacBook M1/M2" \
sem sinais de Pro (Touch Bar, ventilador, ProMotion, 14"/16") use "air" e reduza a \
`confidence`; "macbook" apenas para o MacBook 12" (2015-2017).
- SINAIS QUE DESVALORIZAM (liste em `defects` com a palavra do vendedor): no \
enciende, pantalla rota/manchada, placa danada, mojado/oxidado, para piezas, \
bateria com "servicio recomendado" ou muitos ciclos ("battery_cycles" se citado), \
icloud/bloqueo de activacion, "solo caja", "solo cambio", teclado ou trackpad \
com fallo, carcasa golpeada.
- `battery_cycles`: numero de ciclos se citado. `screen_inches`: 13/14/15/16 se \
citado. Omita o que nao souber; NAO invente."""

_EXTRA_FIELDS = {
    "family": {"type": "string", "enum": ["air", "pro", "macbook", "neo", "unknown"]},
    "chip": {"type": "string"},
    "ram_gb": {"type": "integer"},
    "ssd_gb": {"type": "integer"},
    "screen_inches": {"type": "number"},
    "battery_cycles": {"type": "integer"},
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
    "teclado_com_falha": {"type": "boolean"},
}


def _build_keys(data: dict):
    """Extracted data -> (variant_key, fallback_key, assumed specs)."""
    variant, assumed = build_variant_key(
        data.get("family"),
        data.get("chip"),
        data.get("ram_gb"),
        data.get("ssd_gb"),
        data.get("screen_inches"),
    )
    fallback = build_fallback_key(data.get("family"), data.get("chip"))
    return variant, fallback, assumed


# Corroboration: the chip needs the seller's word, RAM/SSD also accept the
# structured field, and anything unproven falls to the base config.

_INTEL_RX = re.compile(r"\b(intel|core|i[3579])\b")
# Macs up to 2020 were Intel. Refuting evidence only.
_INTEL_YEAR_RX = re.compile(r"\b(200[6-9]|201[0-9]|2020)\b")
_NEO_RX = re.compile(r"\bneo\b")
# M-series claim in the text.
_M_CHIP_RX = re.compile(r"\bm[1-9]\d?\b")

# "10-core CPU" describes Apple Silicon, not Intel Core.
_NCORE_RX = re.compile(r"\b\d+\s*-?\s*core\b")


def _sem_ncore(texto: str) -> str:
    """Strip "N-core" before looking for Intel signs."""
    return _NCORE_RX.sub(" ", texto)


def _snap_ssd(n: int) -> int:
    """Snap to the canonical step, or "1TB" read as 1000 would split the variant."""
    return min(_SSD_SOLO, key=lambda s: abs(s - n))


def _chip_evidence(chip: str | None, strong: str, weak: str) -> tuple[str | None, str]:
    """(effective chip, evidence). An unechoed suffix degrades to the base chip."""
    c = normalize_chip(chip)
    if c is None:
        return None, "none"
    if c == "intel":
        if _INTEL_RX.search(strong) or _INTEL_YEAR_RX.search(strong):
            return "intel", "text"
        if _INTEL_RX.search(weak):
            return "intel", "props"
        return None, "none"
    base = c.split("_")[0]  # m1_pro -> m1
    # Back to canonical, or the Neo guards read a bare "a18" as a contradiction.
    degradado = _CHIP_ALIASES.get(base, base)
    if re.search(rf"\b{base}\b", strong):
        if c == base or re.search(rf"\b{base}[\s\-]*{c.split('_', 1)[1]}\b", strong):
            return c, "text"
        return degradado, "text"  # suffix unconfirmed
    if re.search(rf"\b{base}\b", weak):
        return (c if c == base else degradado), "props"
    return None, "none"


# A bare "512" may be a price, which would "prove" an SSD and inflate the
# discount. So no currency or odd unit after it, and no price word before.
_RUIDO_APOS_SSD = (
    r"(?!\s*(?:€|\$|(?:eur|euros?|pavos|d[oó]lares?|dias?|semanas?|meses?"
    r"|a[nñ]os?|ciclos?|unidades?|piezas?|fotos?|km|cm|mm|wh|mah|nits?|hz)\b))"
)
# Separate assertions because `re` needs fixed-width lookbehinds.
_PRECO_ANTES_SSD = r"(?<!\bpor\s)(?<!\bprecio\s)(?<!\bprecio:\s)(?<!\ben\s)"


def _ssd_solto_rx(valor: int) -> re.Pattern[str]:
    return re.compile(rf"{_PRECO_ANTES_SSD}\b{valor}\b{_RUIDO_APOS_SSD}")


def _num_evidence(value, strong: str, weak: str, is_ssd: bool) -> int | None:
    """RAM/SSD canonical value if the text echoes it, else None."""
    n = _to_int(value)
    if n is None or n <= 0:
        return None
    canon = _snap_ssd(n) if is_ssd else n
    # the echo may use the LLM's number (1000) or the canonical one
    for v in {n, canon}:
        if re.search(rf"\b{v}\s*gb?\b", strong) or re.search(rf"\b{v}\s*gb?\b", weak):
            return canon
        if re.search(rf"\b\d{{1,2}}\s*/\s*{v}\b|\b{v}\s*/\s*\d{{3,4}}\b", strong):
            return canon  # "8/256" form
        if is_ssd and v in _SSD_SOLO and _ssd_solto_rx(v).search(strong):
            return canon  # bare 256/512 are neither a year nor a screen size
    if (
        is_ssd
        and canon in (1024, 2048, 4096, 8192)
        and re.search(rf"\b{canon // 1024}\s*tb\b", strong)
    ):
        return canon
    return None


_CHIP_NO_TEXTO_RX = re.compile(r"\bm([1-9]\d?)(?:[\s\-]*(pro|max))?\b")
_FAMILIA_NO_TEXTO_RX = re.compile(r"\bmac\s*book\s+(pro|air)\b")


def _chip_do_texto(strong: str) -> str | None:
    """The chip the seller wrote, if only one."""
    achados = set(_CHIP_NO_TEXTO_RX.findall(strong))
    geracoes = {g for g, _ in achados}
    sufixos = {s for _, s in achados if s}
    if len(geracoes) != 1 or len(sufixos) > 1:
        return None
    chip = f"m{geracoes.pop()}" + (f"_{sufixos.pop()}" if sufixos else "")
    return normalize_chip(chip)


def _preencher_do_texto(data: dict, strong: str) -> dict:
    """Fill in chip and family that the AI omitted and the seller wrote."""
    data = dict(data)
    if not data.get("chip") or str(data.get("chip")).lower() == "unknown":
        chip = _chip_do_texto(strong)
        if chip:
            data["chip"] = chip
    fam = (data.get("family") or "").strip().lower()
    if not fam or fam == "unknown":
        familias = set(_FAMILIA_NO_TEXTO_RX.findall(strong))
        if len(familias) == 1:
            data["family"] = familias.pop()
    return data


def _familia(dados: dict) -> str:
    return (dados.get("family") or "").strip().lower()


def _refutar_chip(eff: dict, ev: dict, chip: str) -> None:
    ev["chip_refutado"] = chip
    eff["chip"] = None
    ev["chip"] = "none"


def _corroborar_chip(data: dict, eff: dict, ev: dict, strong: str, weak: str) -> None:
    chip, chip_ev = _chip_evidence(data.get("chip"), strong, weak)
    eff["chip"] = chip
    ev["chip"] = chip_ev
    # Keep an unknown chip in a parallel field for `unknown_spec`. `build_keys` reads
    # only `chip`, so no key comes out of it.
    bruto = (data.get("chip") or "").strip().lower()
    if bruto and bruto != "unknown" and normalize_chip(bruto) is None:
        eff["chip_desconhecido"] = bruto
    if chip_ev == "props":
        # chip only in the structured field, which is auto-filled and unreliable
        ev["confidence_cap"] = 0.4
        # Seller text pointing to Intel beats the field. `_M_CHIP_RX` spares text that
        # names another M chip, which the LLM may simply have misread.
        if (
            chip not in (None, "intel")
            and not _M_CHIP_RX.search(strong)
            and (_INTEL_RX.search(_sem_ncore(strong)) or _INTEL_YEAR_RX.search(strong))
        ):
            _refutar_chip(eff, ev, chip)
    # Title claims M-series but also says Intel ("M1 2015 core i5"): no key. An old
    # year alone does not refute ("garantia hasta 2020").
    elif chip_ev == "text" and chip != "intel" and _INTEL_RX.search(_sem_ncore(strong)):
        _refutar_chip(eff, ev, chip)


def _corroborar_neo(data: dict, eff: dict, ev: dict, strong: str) -> None:
    # Only the Neo uses A18 Pro, so naming it is evidence of the chip.
    if _familia(data) != "neo" or not _NEO_RX.search(strong):
        return
    if eff.get("chip") is None and not _M_CHIP_RX.search(strong):
        # Fill only, and not if an M chip is also claimed (keyword spam).
        eff["chip"] = "a18_pro"
        ev["chip"] = "text"
    elif eff.get("chip") not in (None, "a18_pro"):
        # There is no Neo with an M chip.
        eff["family"] = None
        ev["family"] = "none"


def _corroborar_familia(data: dict, eff: dict, ev: dict, strong: str, weak: str) -> None:
    # unconfirmed "pro" falls back to "air", the price floor
    fam = _familia(data)
    if fam in ("air", "pro") and not re.search(rf"\b{fam}\b", strong + " " + weak):
        eff["family"] = "air"
        ev["family"] = "none"


def _corroborar_tela(eff: dict, ev: dict, strong: str) -> None:
    """The stated screen size may also correct the chip's Pro/Max suffix."""
    # The seller's screen size beats the AI's.
    pol_texto = polegada_do_texto(strong)
    if not pol_texto:
        return
    eff["screen_inches"] = pol_texto
    if _familia(eff) != "pro":
        return
    chip = eff.get("chip") or ""
    # Plain M1/M2 never had a 14" or 16" Pro, so this is a Pro chip with the suffix
    # dropped.
    if pol_texto in (14, 16) and chip in ("m1", "m2"):
        ev["chip_pela_tela"] = chip
        eff["chip"] = f"{chip}_pro"
    # The reverse: a 13" "M1 Pro" is a MacBook Pro with a plain chip. If that chip
    # never had 13", the text contradicts itself: no key.
    elif pol_texto == 13 and chip.endswith(("_pro", "_max")):
        base = chip.split("_")[0]
        ev["chip_pela_tela"] = chip
        if 13 in (polegadas_validas("pro", base) or ()):
            eff["chip"] = base
        else:
            _refutar_chip(eff, ev, chip)


def _corroborar_memoria(data: dict, eff: dict, ev: dict, strong: str, weak: str) -> None:
    for field, is_ssd in (("ram_gb", False), ("ssd_gb", True)):
        if data.get(field) is None:
            continue
        canon = _num_evidence(data.get(field), strong, weak, is_ssd)
        if canon is not None:
            ram_ok, ssd_ok = config_valida(
                eff.get("chip"),
                None if is_ssd else canon,
                canon if is_ssd else None,
            )
            if not (ram_ok and ssd_ok):
                # Never sold: treat as unproven rather than rounding to a nearby option.
                ev[f"{field}_impossivel"] = canon
                canon = None
        if canon is None:
            eff[field] = None  # build_keys assumes the base and marks "assumed"
            ev[field] = "none"
        else:
            eff[field] = canon  # 1000 -> 1024


def _descartar_impossiveis(eff: dict, ev: dict) -> None:
    # Chip that never existed in that family: no key.
    if not familia_valida(eff.get("chip"), _familia(eff)):
        eff["family"] = None
        ev["family"] = "none"

    # Impossible config plus a field-only chip: distrust the chip.
    if ev.get("chip") == "props" and any(k.endswith("_impossivel") for k in ev):
        eff["chip"] = None
        ev["chip"] = "none"


def _corroborate(data: dict, strong: str, weak: str) -> tuple[dict, dict]:
    strong = (strong or "").lower()
    weak = (weak or "").lower()
    data = _preencher_do_texto(data, strong)
    eff = dict(data)
    ev: dict = {}

    # Order matters: each step reads the chip and family left by the previous ones.
    _corroborar_chip(data, eff, ev, strong, weak)
    _corroborar_neo(data, eff, ev, strong)
    _corroborar_familia(data, eff, ev, strong, weak)
    _corroborar_tela(eff, ev, strong)
    _corroborar_memoria(data, eff, ev, strong, weak)
    _descartar_impossiveis(eff, ev)
    return eff, ev


def _unknown_spec(data: dict) -> str | None:
    """What prevented the key: unknown family or chip (from the effective payload)."""
    fam = (data.get("family") or "").strip().lower()
    if fam and fam != "unknown" and fam not in FAMILIES:
        return f"familia {fam}"
    desconhecido = (data.get("chip_desconhecido") or "").strip().lower()
    if desconhecido:
        return f"chip {desconhecido}"
    # For callers passing the raw payload; inert on the effective one, whose `chip`
    # is always canonical or None.
    chip = (data.get("chip") or "").strip().lower()
    if chip and chip != "unknown" and normalize_chip(chip) is None:
        return f"chip {chip}"
    return None


# Chip mention in the AI's complaint; the suffix is greedy.
_CHIP_MENCAO_RX = re.compile(r"\ba18(?:[\s\-]*pro)?\b|\bm[1-9]\d?(?:[\s\-]*(?:pro|max))?\b")


def _denied_spec(data: dict) -> str | None:
    """A catalog chip the AI rejected as non-existent."""
    if data.get("is_target"):
        return None
    for item in data.get("inconsistencies") or []:
        texto = str(item).lower()
        for m in _CHIP_MENCAO_RX.finditer(texto):
            chip = normalize_chip(m.group(0))
            if chip in (None, "intel"):
                continue
            if negado_perto(texto, m.start(), m.end()):
                return chip
    return None


# Serious defects, matched against the LLM's `defects` list.
_GRAVE_RX = re.compile(
    r"no\s*(enciende|arranca|funciona|carga|da\s*(imagen|v[íi]deo))"
    r"|(pantalla|display)\s*(rot|rajad|estallad|manchad|no\s*funciona)"
    r"|sin\s*(imagen|v[íi]deo)"
    r"|placa\s*(quemad|estropead|da[ñn]ad)"
    r"|mojad|oxidad"
    r"|para\s*piezas|solo\s*piezas|despiece"
    r"|icloud|bloqueo\s*de\s*activaci[óo]n"
    r"|solo\s*cambio|permuto\s*solo|solo\s*(la\s*)?caja"
)


def _score_penalty(ext: dict) -> float:
    """-8 for a heavily cycled battery."""
    cycles = ext.get("battery_cycles")
    return -8.0 if isinstance(cycles, int) and cycles > 800 else 0.0


# Explicit Intel in the title. 2020 is not listed: many M1 Air titles give only
# the year. "blanco" means the old white model only when no M chip follows.
_TITULO_FORA_RX = re.compile(
    r"\bintel\b|\bcore\s*i[3579]\b|\bi[3579]\b"
    r"|\b(200[6-9]|201[0-9])\b"
    r"|\bwhite\b|\bblanco\b(?!.*\bm[1-9])"
)
# An in-scope sign in the title wins over an old one.
_TITULO_DENTRO_RX = re.compile(r"\bm[1-9]\d?\b|\bneo\b|\b(202[1-9])\b")


# See `palavra_do_produto` in base.py.
_PALAVRA_RX = re.compile(r"ma[ck]+\s*-?\s*bo+c?k|mcbook|macbok|\bmbp\b|\bmba\b")


def _out_of_scope(titulo: str | None) -> bool:
    """The title names only out-of-scope MacBooks, so skip the detail request."""
    t = (titulo or "").lower()
    return bool(_TITULO_FORA_RX.search(t)) and not _TITULO_DENTRO_RX.search(t)


PROFILE = ProductProfile(
    key="macbook",
    display_name="MacBook",
    noun="MacBook",
    prompt_rules=_PROMPT_RULES,
    extra_fields=_EXTRA_FIELDS,
    build_keys=_build_keys,
    label=variant_label,
    is_ambiguous=is_ambiguous,
    corroborate=_corroborate,
    unknown_spec=_unknown_spec,
    denied_spec=_denied_spec,
    grave_defect_rx=_GRAVE_RX,
    score_penalty=_score_penalty,
    out_of_scope=_out_of_scope,
    palavra_do_produto=_PALAVRA_RX,
    spec_props=("brand", "model", "storage_capacity", "condition"),
    # Anything cheaper is a symbolic price.
    ref_price_floor_eur=150,
)

register(PROFILE)
