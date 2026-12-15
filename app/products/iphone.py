"""iPhone profile. Key: {model}_{storage}, e.g. iphone_13_128."""

from __future__ import annotations

import re

from app.products import senales_es
from app.products.base import ProductProfile, register
from app.products.canon import negado_perto
from app.products.canon import para_inteiro as _to_int

# The catalog is a rule, not a table, so a new generation works without edits.

# Older models are recognized and ignored (see `_unknown_spec`).
_GEN_MIN = 13
# Newest generation this catalog knows.
_GEN_MAX_CONHECIDA = 17
# Roughly two future releases are accepted as real; "iPhone 47" is not.
_GEN_FOLGA_FUTURA = 2
_GEN_MAX_PLAUSIVEL = _GEN_MAX_CONHECIDA + _GEN_FOLGA_FUTURA

# Generation 12 is in scope only as Pro and Pro Max.
_GEN_EXCECAO = 12
_SUFIXOS_DA_EXCECAO = frozenset({"pro", "pro_max"})


def _no_escopo(gen: int, sufixo: str) -> bool:
    """Is this generation and suffix in scope?"""
    if gen == _GEN_EXCECAO:
        return sufixo in _SUFIXOS_DA_EXCECAO
    return _GEN_MIN <= gen <= _GEN_MAX_PLAUSIVEL


_ANO_POR_GERACAO = {13: 2021, 14: 2022, 15: 2023, 16: 2024, 17: 2025}

# Models without a generation number: key -> (base GB, year).
_NOMINAIS: dict[str, tuple[int, int]] = {
    "iphone_air": (256, 2025),
}

_SUFIXOS = ("mini", "plus", "pro_max", "pro", "air", "e")  # longest first
_MODEL_RX = re.compile(rf"^iphone_(\d{{1,3}})(?:_({'|'.join(_SUFIXOS)}))?$")

# 64 only serves as a rounding step; no model in scope starts there.
_STORAGES = (64, 128, 256, 512, 1024, 2048)


def _canonizar(model: str) -> str:
    """Free-form listing text -> canonical form, ignoring scope."""
    m = model.strip().lower().replace("-", "_")
    m = re.sub(r"\s+", "_", m)
    m = re.sub(r"^iphone(?=[0-9a-z])", "iphone_", m)
    # Split glued spellings: "13promax" -> "13_promax", "16e" -> "16_e".
    m = re.sub(r"(\d)(?=[a-z])", r"\1_", m)
    m = m.replace("promax", "pro_max")  # after the split
    if not m.startswith("iphone"):
        m = "iphone_" + m  # accepts bare "13_pro" or "air"
    m = m.replace("iphone_iphone", "iphone")
    return re.sub(r"_+", "_", m).strip("_")


def _parse_model(model_key: str) -> tuple[int, str] | None:
    """Canonical key -> (generation, suffix). None for named models and junk."""
    match = _MODEL_RX.match(model_key)
    if match is None:
        return None
    return int(match.group(1)), match.group(2) or ""


def _normalize_model(model: str | None) -> str | None:
    """Listing text -> canonical key, or None when out of scope."""
    if not model:
        return None
    m = _canonizar(model)
    if m in _NOMINAIS:
        return m
    parsed = _parse_model(m)
    if parsed is None:
        return None
    gen, sufixo = parsed
    return m if _no_escopo(gen, sufixo) else None


def _base_storage(model_key: str) -> int | None:
    """Factory base storage, assumed when the listing gives none (worst case)."""
    if model_key in _NOMINAIS:
        return _NOMINAIS[model_key][0]
    parsed = _parse_model(model_key)
    if parsed is None:
        return None
    gen, sufixo = parsed
    if not _no_escopo(gen, sufixo):
        return None
    # Future generations inherit this base too.
    if gen >= 17:
        return 256
    if gen in (15, 16) and sufixo == "pro_max":
        return 256
    return 128  # 13, 14 and the rest of 15 and 16


def _snap_storage(gb: int | None) -> int | None:
    if not gb:
        return None
    return min(_STORAGES, key=lambda s: abs(s - gb))


def _storage_acima_do_catalogo(data: dict) -> int | None:
    """Raw storage above any known configuration."""
    bruto = _to_int(data.get("storage_gb"))
    return bruto if bruto is not None and bruto > max(_STORAGES) else None


_STORAGE_GB_RX = re.compile(rf"\b({'|'.join(str(gb) for gb in _STORAGES)})\s*g(?:b)?\b")
_STORAGE_TB_RX = re.compile(r"\b([12])\s*t(?:b)?\b")
_STORAGE_CONFLICT = "_storage_conflict"


def _storages_declarados(texto: str) -> set[int]:
    """Storage values written with a unit, in GB."""
    encontrados = {int(m.group(1)) for m in _STORAGE_GB_RX.finditer(texto)}
    encontrados.update(int(m.group(1)) * 1024 for m in _STORAGE_TB_RX.finditer(texto))
    return encontrados & set(_STORAGES)


# Models that exist but are out of scope. Recognizing them keeps them from being
# reported as a catalog gap.
_MODELO_ANTIGO_RX = re.compile(
    r"^iphone_(?:(?:[1-9]|1[01])(?:_(?:mini|plus|pro_max|pro|e))?"
    r"|12(?:_(?:mini|plus|e))?"
    r"|x|xr|xs|xs_max|se(?:_[1-9])?)$"
)


def _unknown_spec(data: dict) -> str | None:
    """What the catalog did not recognize; out-of-scope old models stay silent."""
    if data.get(_STORAGE_CONFLICT):
        return "capacidade contraditoria"
    storage_acima = _storage_acima_do_catalogo(data)
    if storage_acima is not None:
        return f"capacidade {storage_acima}GB"
    bruto = (data.get("model") or "").strip()
    if not bruto:
        return None
    if _normalize_model(bruto) is not None:
        return None
    if _MODELO_ANTIGO_RX.match(_canonizar(bruto)):
        return None
    return f"modelo {bruto}"


def _build_keys(data: dict):
    model = _normalize_model(data.get("model"))
    if model is None:
        return None, None, []
    if data.get(_STORAGE_CONFLICT):
        # Two storages declared: only storage is in doubt, so keep the coarse key.
        return None, model, []
    if _storage_acima_do_catalogo(data) is not None:
        return None, None, []
    assumed: list[str] = []
    storage = _snap_storage(_to_int(data.get("storage_gb")))
    base = _base_storage(model)
    # Storage below the model's base is bad data and would create a phantom variant.
    if storage is None or base is not None and storage < base:
        storage = base
        assumed.append("capacidade")
    return f"{model}_{storage}", model, assumed


def _label(variant_key: str | None) -> str:
    if not variant_key:
        return "iPhone nao identificado"
    parts = variant_key.split("_")
    # The last part is storage only if it is a real size; in "iphone_13" it is the
    # model.
    storage = None
    if len(parts) > 1 and parts[-1].isdigit() and int(parts[-1]) in _STORAGES:
        storage = int(parts[-1])
        parts = parts[:-1]
    # Apple writes "iPhone 16e" without a space.
    if len(parts) > 1 and parts[-1] == "e" and parts[-2].isdigit():
        parts = parts[:-2] + [parts[-2] + "e"]
    name = " ".join({"iphone": "iPhone"}.get(p, p.capitalize()) for p in parts)
    if storage:
        name += f" {storage}GB"
    return name


def _modelos_do_catalogo(anos=None, nominais=None) -> list[tuple[str, int]]:
    """(label, year) per model. Over-affirming is harmless; doubting a real one is not."""
    anos = _ANO_POR_GERACAO if anos is None else anos
    nominais = _NOMINAIS if nominais is None else nominais
    out: list[tuple[str, int]] = []
    for gen, ano in anos.items():
        for sufixo in ("", "mini", "e", "plus", "pro", "pro_max"):
            chave = f"iphone_{gen}" + (f"_{sufixo}" if sufixo else "")
            if _normalize_model(chave) is None:
                continue
            # "e" models ship the year after their line; the AI refuses on "future" years.
            out.append((_label(chave), ano + 1 if sufixo == "e" else ano))
    for chave, (_base, ano) in nominais.items():
        out.append((_label(chave), ano))
    return out


def _frase_modelos_reais(anos=None, nominais=None) -> str:
    """Models with their years, for the prompt to affirm they exist."""
    modelos = _modelos_do_catalogo(anos, nominais)
    return ", ".join(f"{r} ({a})" for r, a in sorted(modelos, key=lambda x: (x[1], x[0])))


# Batch models predate recent iPhones and refuse them in bulk, so the prompt has
# to state that they exist.
_PROMPT_RULES = f"""\
- Os iPhones a seguir EXISTEM de verdade, com o ano de lancamento entre parenteses: \
{_frase_modelos_reais()}. Anuncio que cite qualquer um deles NAO e clone, NAO e fraude e \
NAO e produto inexistente. NUNCA registre em `inconsistencies` que um desses modelos nao \
existe, que nao foi lancado ou que o ano e futuro.
- A Apple lanca iPhone TODO ANO. Se o anuncio citar uma geracao maior que as listadas \
(por exemplo {_GEN_MAX_CONHECIDA + 1} ou {_GEN_MAX_CONHECIDA + 2}), ela e REAL e voce \
apenas nao a conhece: preencha `model` normalmente e NAO recuse o anuncio.
- Os anuncios estao em ESPANHOL (Wallapop, Espanha).
- `is_target`: false para acessorios (funda, protector de pantalla, cargador, \
auriculares), pecas avulsas, Android, replicas/clones ou qualquer coisa que nao seja \
um iPhone da Apple.
- ESCOPO: interessam iPhone de geracao {_GEN_MIN} em diante, o iPhone Air, e \
tambem o iPhone 12 Pro e o iPhone 12 Pro Max. Para os demais modelos antigos \
(iPhone 12, 12 mini, 11, X, XR, XS, SE...), preencha `model` com o que o \
anuncio diz e siga normalmente, o sistema decide o que fazer com eles.
- `model`: canonico com underscore, ex: iphone_13, iphone_13_pro, iphone_13_pro_max, \
iphone_16_e, iphone_17_pro_max, iphone_air. Se o anuncio disser so "iPhone 13", use \
iphone_13 (nao assuma Pro). Omita se nao der para saber.
- `storage_gb`: capacidade em GB (64, 128, 256, 512, 1024, 2048). Prefira o que o \
vendedor DIZ no titulo/descricao; os campos estruturados do Wallapop sao preenchidos \
pelo vendedor e as vezes vem errados. Se o vendedor nao disser, OMITA.
- `battery_health_pct`: saude da bateria em % se citada ("bateria al 87%", "salud de \
bateria 89%"). Omita se nao for citada, nao chute.
- SINAIS QUE DESVALORIZAM. Liste em `defects`, com a palavra do vendedor, sempre que o \
anuncio indicar qualquer um destes, inclusive em redacao indireta:
  * Face ID inoperante: "face id no funciona", "sin face id", "no reconoce la cara".
  * iCloud ou ativacao bloqueada: "icloud bloqueado", "cuenta del dueno anterior", \
"no tengo la contrasena", "bloqueo de activacion".
  * IMEI ou operadora: "imei reportado", "bloqueado por la operadora", "con informe", \
"solo funciona con sim extranjera".
  * Tela trocada por peca nao original: "pantalla no original", "pantalla generica", \
"incell", "aparece aviso de pieza desconocida", "sin true tone".
  * Bateria trocada por peca nao original: "bateria no original", "aviso de pieza \
desconocida en la bateria".
  * Trinca, rachadura ou vidro quebrado: diga SEMPRE de que lado ("en la pantalla" \
ou "en la trasera"), porque valem coisas diferentes.
  * Camera ou audio com defeito: "camara borrosa", "microfono no funciona", \
"altavoz bajo".
  * Aparelho molhado, oxidado, que no enciende, ou vendido para piezas.
  * "solo caja" (vende so a caixa), "replica"/"clon", "solo cambio" (so troca).
  * Observacao: "solo eSIM" NAO e defeito.
- CAMPOS ESTRUTURADOS DE ESTADO (so preencha quando o texto indicar):
  * `tela`: "ok", "arranhada" (so riscos esteticos), "danificada" (trincada, picazo, mancha, linhas, pixel morto, tactil nao funciona), "trocada_terceiros" (nao original, generica, incell, compatible, sin true tone, ou trocada sem citar Apple), "trocada_apple" (trocada na Apple/SAT oficial), ou "desconhecido".
  * `traseira_trincada`: true se a tampa/cristal traseiro estiver trincado ou quebrado.
  * `vidro_trincado_sem_lado`: true se citar vidro/cristal trincado ou estallado sem esclarecer se e frente ou traseira.
  * `camera_ou_face_id`: true se Face ID ou alguma camera/lente tiver defeito ou vidro da lente quebrado.
  * `bloqueado`: true se tiver iCloud, operadora, IMEI ou MDM bloqueado.
  * `bateria_trocada`: true se a bateria foi trocada por peca nao original ou compativel.
- Registre em `inconsistencies` divergencias entre titulo, descricao e campos \
estruturados (ex: titulo "13 Pro" mas campo diz "13")."""

_EXTRA_FIELDS = {
    "model": {"type": "string"},
    "storage_gb": {"type": "integer"},
    "battery_health_pct": {"type": "integer"},
    "color": {"type": "string"},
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
    "traseira_trincada": {"type": "boolean"},
    "vidro_trincado_sem_lado": {"type": "boolean"},
    "camera_ou_face_id": {"type": "boolean"},
    "bloqueado": {"type": "boolean"},
    "bateria_trocada": {"type": "boolean"},
}


# Longest suffix first in the alternation.
_MODELO_NO_TEXTO = re.compile(
    r"\biphone[\s\-]*(\d{1,2})[\s\-]*(pro[\s\-]*max|pro|plus|mini|max|e)?\b"
)


def _modelo_do_texto(texto: str) -> str | None:
    """The only iPhone model named in the text, or None."""
    achados = set()
    for gen, sufixo in _MODELO_NO_TEXTO.findall(texto or ""):
        sufixo = re.sub(r"[\s\-]+", "_", sufixo or "")
        if sufixo == "max":  # "15 max" means Pro Max
            sufixo = "pro_max"
        chave = f"iphone_{gen}" + (f"_{sufixo}" if sufixo else "")
        achados.add(chave)
    if len(achados) != 1:
        return None
    return _normalize_model(achados.pop())


def _corroborate(data: dict, strong: str, weak: str) -> tuple[dict, dict]:
    """The model needs an echo in the text; storage without one falls to base."""
    eff = dict(data)
    ev: dict = {}
    strong = (strong or "").lower()
    weak = (weak or "").lower()
    if not (data.get("model") or "").strip():
        # The AI sometimes returns storage and omits the model.
        inferido = _modelo_do_texto(strong)
        if inferido is not None:
            data = {**data, "model": inferido}
            eff["model"] = inferido
            ev["model_inferido"] = True
    model = _normalize_model(data.get("model"))
    if model is not None:
        # "iphone_13_pro" needs "13 pro" in the text; "iphone_air" needs "air".
        sig = model.removeprefix("iphone_").replace("_", r"[\s\-]*")
        parsed = _parse_model(model)
        if parsed is not None and not parsed[1]:
            # A bare number matches warranty months and the like, so require "iphone" next
            # to it, and no suffix after it ("13 pro max" is another model).
            sufixos_txt = "|".join(s.replace("_", r"[\s\-]*") for s in _SUFIXOS)
            eco_rx = re.compile(rf"\biphone[\s\-]*{sig}\b(?![\s\-]*(?:{sufixos_txt})\b)")
        else:
            eco_rx = re.compile(rf"\b{sig}\b")
        if ev.get("model_inferido") or eco_rx.search(strong):
            # inferred from the text, so already echoed
            ev["model"] = "text"
        elif eco_rx.search(weak):
            ev["model"] = "props"
            ev["confidence_cap"] = 0.4
        else:
            eff["model"] = None
            ev["model"] = "none"
    storages_strong = _storages_declarados(strong)
    storages_weak = _storages_declarados(weak)
    if len(storages_strong | storages_weak) > 1:
        # Two real capacities declared: do not choose.
        eff[_STORAGE_CONFLICT] = True
        ev["storage_gb"] = "conflict"
        return eff, ev

    gb = _to_int(data.get("storage_gb"))
    # 2048 is written as "2 tb", and the LLM returns 2000 or 500, so look for both
    # the raw and the snapped value. `eff` keeps the raw one.
    degraus = {v for v in (gb, _snap_storage(gb)) if v}
    if gb is not None and not any(
        re.search(rf"\b{v}\s*gb?\b", strong + " " + weak)
        or (v in (1024, 2048) and re.search(rf"\b{v // 1024}\s*tb\b", strong))
        for v in degraus
    ):
        eff["storage_gb"] = None  # `_build_keys` assumes the base
        ev["storage_gb"] = "none"
    return eff, ev


# Out-of-scope model named in the title. The final `\b` keeps "SE" from matching
# "SEMINUEVO", a very common word; `s?` covers 6s/5s/4s.
_TITULO_FORA_RX = re.compile(
    r"\biphone\s*(?:1[0-2]|[1-9])s?\b"
    r"|\biphone\s*(?:x|xr|xs)\b"
    r"|\biphone\s*se\b"
)
# In-scope model in the title wins over an old one ("13, cambio por 11"). The
# 12 Pro branch must come first, or `_TITULO_FORA_RX` would discard it.
_TITULO_DENTRO_RX = re.compile(
    r"\biphone\s*12\s*pro\b"
    r"|\biphone\s*(?:1[3-9]|[2-9]\d)\b"
    r"|\biphone\s*air\b"
)


# See `palavra_do_produto` in base.py. Covers common typos and model-only
# titles, unless another brand is named ("Xiaomi 12 Pro").
_OUTRA_MARCA = (
    r"xiaomi|redmi|poco|samsung|galaxy|oppo|realme|huawei|honor"
    r"|oneplus|motorola|moto|pixel|vivo|nothing|tcl|zte"
)
_PALAVRA_RX = re.compile(
    r"i\s*-?\s*ph?o?ne?|ipho|ifone|ihpone|ihone|ipone|iphne"
    rf"|^(?!.*\b(?:{_OUTRA_MARCA})\b).*(?:\bphone\b"
    r"|\b1[2-9]\s*(?:pro|plus|mini|max)\b|\b1[6-9]e\b|\bpro\s*max\b)"
)


def _out_of_scope(titulo: str | None) -> bool:
    """The title names only old models, so skip the detail request."""
    t = (titulo or "").lower()
    return bool(_TITULO_FORA_RX.search(t)) and not _TITULO_DENTRO_RX.search(t)


# Patterns are shared (`senales_es`); this profile picks flags and weights.
_GRAVE_RX = senales_es.GRAVE_RX

# Listed explicitly so a new shared flag does not change iPhone scoring.
_FLAGS = (
    "icloud_bloqueado",
    "imei_bloqueado",
    "no_enciende",
    "piezas",
    "mojado",
    "face_id_inoperante",
    "pantalla_cambiada",
    "pantalla_rota",
    "trasera_rota",
    "camara_o_audio",
    "bateria_cambiada",
    "precintado_o_garantia",
)

_text_flags = senales_es.construir_text_flags(_FLAGS)

# Points only for positive signals; defects use the euro table below.
_PESOS: dict[str, int] = {
    "precintado_o_garantia": 3,
}

# Euros taken off the target price. Signals about the same part are grouped so it
# is not charged twice.
_REFERENCE_DISCOUNTS_EUR: dict[str, float] = {
    "face_id_inoperante": 120.0,
    "pantalla_cambiada": 80.0,
    "pantalla_rota": 120.0,
    "camara_o_audio": 80.0,
    "trasera_rota": 50.0,
    "bateria_cambiada": 40.0,
}


def _reference_discount_eur(ext: dict) -> float:
    flags = set(ext.get("flags") or [])
    total = 0.0
    if "face_id_inoperante" in flags:
        total += _REFERENCE_DISCOUNTS_EUR["face_id_inoperante"]
    total += max(
        (_REFERENCE_DISCOUNTS_EUR[f] for f in ("pantalla_cambiada", "pantalla_rota") if f in flags),
        default=0.0,
    )
    for flag in ("camara_o_audio", "trasera_rota", "bateria_cambiada"):
        if flag in flags:
            total += _REFERENCE_DISCOUNTS_EUR[flag]

    saude = _to_int(ext.get("battery_health_pct"))
    if saude is not None and saude < 80:
        total += 80.0
    return total


def _score_penalty(ext: dict) -> float:
    """Positive bonuses only; repair costs are already off the reference price."""
    total = float(sum(_PESOS.get(f, 0) for f in ext.get("flags") or []))
    saude = _to_int(ext.get("battery_health_pct"))
    if saude is not None and saude >= 95:
        total += 3
    return total


def _denied_spec(data: dict) -> str | None:
    """A catalog model the AI rejected as non-existent."""
    if data.get("is_target"):
        return None
    modelo = _normalize_model(data.get("model"))
    if modelo is None:
        return None
    # Also accept "17 pro", "17-pro" and "17e".
    sig = modelo.removeprefix("iphone_").replace("_", r"[\s\-]*")
    alvo = re.compile(rf"\b{sig}\b")
    for item in data.get("inconsistencies") or []:
        texto = str(item).lower()
        for m in alvo.finditer(texto):
            if negado_perto(texto, m.start(), m.end()):
                return modelo
    return None


PROFILE = ProductProfile(
    key="iphone",
    display_name="iPhone",
    noun="iPhone",
    prompt_rules=_PROMPT_RULES,
    extra_fields=_EXTRA_FIELDS,
    build_keys=_build_keys,
    unknown_spec=_unknown_spec,
    denied_spec=_denied_spec,
    grave_defect_rx=_GRAVE_RX,
    text_flags=_text_flags,
    score_penalty=_score_penalty,
    reference_discount_eur=_reference_discount_eur,
    out_of_scope=_out_of_scope,
    palavra_do_produto=_PALAVRA_RX,
    label=_label,
    corroborate=_corroborate,
    spec_props=("brand", "model", "storage_capacity", "color", "condition"),
    # Anything cheaper is a symbolic price.
    ref_price_floor_eur=100,
)

register(PROFILE)
