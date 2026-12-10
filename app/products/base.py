"""Product profile definition and registry."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass

# Item conditions shared by all products
CONDITIONS = [
    "novo",
    "excelente",
    "bom",
    "regular",
    "defeito_leve",
    "defeito_grave",
    "pecas",
    "unknown",
]
# Conditions kept out of the reference price base and never flagged as a deal
EXCLUDED_CONDITIONS = ("pecas", "defeito_grave")

# Only the defect side of Wallapop's condition menu (`type_attributes.condition`)
# is used. See `estado_declarado`.
_ESTADO_DEFEITO = {"has_given_it_all"}  # "lo ha dado todo" (fully worn out)


# Verdicts stored without calling the AI. Here, not in `app/sweeps.py`, because
# the AI queue and the dashboard read them and must not import the sweeps.
VEREDITO_FORA_DO_ESCOPO = "fora do escopo do perfil"
VEREDITO_SEM_PALAVRA = "titulo sem a palavra do produto"
# Reopened after a title change; keeps the queue from closing it as a duplicate.
VEREDITO_TITULO_NOVO = "reaberto: titulo novo"


def titulo_comparavel(titulo: str | None) -> str:
    """Lowercase title without accents, for the title-based guards."""
    texto = unicodedata.normalize("NFKD", titulo or "")
    return texto.encode("ascii", "ignore").decode().lower()


def sem_palavra_do_produto(perfil: ProductProfile, titulo: str | None) -> bool:
    """The title does not name the profile's product, so skip detail and AI."""
    if perfil.palavra_do_produto is None:
        return False
    return perfil.palavra_do_produto.search(titulo_comparavel(titulo)) is None


def estado_declarado(attrs: dict | None) -> str | None:
    """Raw value of Wallapop's condition menu, or None. Only the defect side is trusted."""
    fechado = (attrs or {}).get("condition_value")
    if fechado:
        return str(fechado)
    valor = (attrs or {}).get("condition")
    return valor.get("value") if isinstance(valor, dict) else None


# Separator between title and description. A plain space would glue "Apple Watch
# Ultra" to "2 cargadores" and read the "2" as the generation.
PAUSA_ENTRE_CAMPOS = ". "


def texto_forte(*partes: str | None) -> str:
    """Join title and description keeping the boundary. Use it to build `corroborate`'s input."""
    limpas = [str(p).strip() for p in partes if p and str(p).strip()]
    if not limpas:
        return ""
    saida = limpas[0]
    for parte in limpas[1:]:
        separador = " " if saida[-1] in ".,;:!?" else PAUSA_ENTRE_CAMPOS
        saida += separador + parte
    return saida


def declarou_defeito(attrs: dict | None) -> bool:
    """Menu says "lo ha dado todo". Only counts if the text confirms a defect."""
    return (estado_declarado(attrs) or "") in _ESTADO_DEFEITO


@dataclass(frozen=True)
class ProductProfile:
    key: str  # stable id, e.g. "macbook"
    display_name: str  # e.g. "MacBook"
    noun: str  # noun used in prompts
    prompt_rules: str  # product-specific extraction rules
    extra_fields: dict  # JSON schema properties beyond the common ones
    # extracted data -> (variant_key, fallback_key, assumed specs)
    build_keys: Callable[[dict], tuple[str | None, str | None, list[str]]]
    label: Callable[[str | None], str]  # variant_key -> human label
    spec_props: tuple[str, ...]  # type_attributes keys shown in the specs line
    example_url: str = ""  # sample Wallapop search for the dashboard
    # Plural name for group headings, since Portuguese cannot be pluralized by
    # suffix. Empty means `display_name`.
    display_name_plural: str = ""
    # (trigger, text) prompt blocks, added when the trigger matches a title in the batch.
    # Titles only: descriptions are untrusted and must not pick the model's instructions.
    prompt_blocks: tuple[tuple[re.Pattern[str], str], ...] = ()
    # True if the variant is too vague to price (e.g. Intel MacBook without a year):
    # no reference base, no alert.
    is_ambiguous: Callable[[str | None], bool] = lambda _vk: False
    # (data, strong_text, weak_text) -> (effective_data, evidence). The LLM invents specs;
    # only those with evidence reach the key. Strong = title + description, weak = attributes.
    corroborate: Callable[[dict, str, str], tuple[dict, dict]] | None = None
    # Effective data -> what the catalog did not recognize, or None. A `corroborate` that
    # blanks a field must keep it in a parallel one (MacBook: `chip_desconhecido`).
    unknown_spec: Callable[[dict], str | None] = lambda _d: None
    # Raw LLM data -> catalog item the AI wrongly claimed does not exist, or None.
    denied_spec: Callable[[dict], str | None] = lambda _d: None
    # Serious defects, matched against the LLM's `defects` list. Per product: a
    # cracked screen condemns a MacBook but is a cheap repair on an iPhone.
    grave_defect_rx: re.Pattern[str] | None = None
    # Flags read from the seller's full text. Complements the LLM because the prompt
    # truncates long descriptions, and it reruns for free on every rescore.
    text_flags: Callable[[str], list[str]] | None = None
    # Score adjustment in points from the derived payload (positive adds).
    score_penalty: Callable[[dict], float] = lambda _ext: 0.0
    # Euros taken off the reference price before computing the margin, for
    # recoverable defects.
    reference_discount_eur: Callable[[dict], float] = lambda _ext: 0.0
    # Title -> True when out of scope, so no detail request is spent. Title only, because
    # platform attributes are auto-filled and unreliable.
    out_of_scope: Callable[[str], bool] = lambda _titulo: False
    # Word the title must contain to reach the AI, common typos included. Wallapop
    # search returns many other products ("iphone 12 pro" brings Xiaomi 12 Pro).
    palavra_do_produto: re.Pattern[str] | None = None
    # Open catalog: the prompt gets existing keys so the AI reuses their spelling.
    afirma_chaves_conhecidas: bool = False
    # No intrinsic score: `derive` rebuilds `extracted` from the raw payload, dropping
    # anything computed on the effective one.
    # Prices (EUR) below this are symbolic and kept out of the comparables.
    ref_price_floor_eur: int = 100
    # Description characters sent to the prompt. Raise it when the decisive facts
    # tend to come at the end of the text.
    limite_descricao: int = 700


# Filled when each profile module is imported.
_REGISTRY: dict[str, ProductProfile] = {}
# In-memory override (`aplicar_efetivos`); only tests write to it now.
_EFETIVO: dict[str, ProductProfile] = {}
_DEFAULT = "generico"


def register(profile: ProductProfile) -> None:
    _REGISTRY[profile.key] = profile
    # Re-registering (tests only) drops the override built on the old version.
    _EFETIVO.pop(profile.key, None)


def get_profile(key: str | None) -> ProductProfile:
    """Profile by key, falling back to the default one."""
    k = key or ""
    return _EFETIVO.get(k) or _REGISTRY.get(k) or _EFETIVO.get(_DEFAULT) or _REGISTRY[_DEFAULT]


def all_profiles() -> list[ProductProfile]:
    """Effective profiles in a stable order, which the UI relies on."""
    de_codigo = list(_REGISTRY)
    criados = sorted(k for k in _EFETIVO if k not in _REGISTRY)
    return [get_profile(k) for k in (*de_codigo, *criados)]


def perfis_de_codigo() -> list[ProductProfile]:
    """Profiles as defined in code, ignoring overrides."""
    return list(_REGISTRY.values())


def aplicar_efetivos(mapa: dict[str, ProductProfile]) -> None:
    """Swap the whole registry by pointer reassignment, atomic for concurrent readers.

    Read `_EFETIVO` through the module, never via `from ... import _EFETIVO`.
    """
    global _EFETIVO
    _EFETIVO = dict(mapa)


def default_profile_key() -> str:
    return _DEFAULT
