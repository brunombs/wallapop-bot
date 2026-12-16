"""Declarative per-search filters (`Search.filtros`) and natural-language translation.

Each search can override defaults for its product profile (screen damage, back
glass, minimum battery health, non-original battery, professional sellers,
off-platform contact, foreign-language ads). Evaluation is pure and deterministic.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass

from app.i18n import N_

log = logging.getLogger(__name__)

BATERIA_MIN_LIMITE = 50
BATERIA_MAX_LIMITE = 100


@dataclass(frozen=True)
class DefinicaoFiltro:
    chave: str
    tipo: str  # "bool" | "int"
    rotulo: str
    perfis: frozenset[str] | None  # None means every profile
    padrao: bool | int | None
    padrao_por_perfil: dict[str, bool | int | None] | None = None
    minimo: int | None = None
    maximo: int | None = None

    def aplica_ao_perfil(self, profile_key: str | None) -> bool:
        if self.perfis is None:
            return True
        return (profile_key or "") in self.perfis

    def valor_padrao(self, profile_key: str | None):
        if self.padrao_por_perfil and profile_key in self.padrao_por_perfil:
            return self.padrao_por_perfil[profile_key]
        return self.padrao


_APPLE = frozenset({"iphone", "ipad", "watch", "macbook"})

DEFINICOES: tuple[DefinicaoFiltro, ...] = (
    DefinicaoFiltro(
        chave="bloquear_tela",
        tipo="bool",
        rotulo=N_("Calar tela trincada, com defeito ou trocada"),
        perfis=_APPLE,
        padrao=True,
    ),
    DefinicaoFiltro(
        chave="bloquear_traseira",
        tipo="bool",
        rotulo=N_("Calar traseira trincada (em vez de baixar o teto)"),
        perfis=frozenset({"iphone"}),
        padrao=False,
    ),
    DefinicaoFiltro(
        chave="bloquear_camera_face_id",
        tipo="bool",
        rotulo=N_("Calar Face ID ou câmera com defeito"),
        perfis=frozenset({"iphone"}),
        padrao=True,
    ),
    DefinicaoFiltro(
        chave="bloquear_bloqueio_apple",
        tipo="bool",
        rotulo=N_("Calar iCloud, operadora, IMEI ou MDM bloqueado"),
        perfis=_APPLE,
        padrao=True,
    ),
    DefinicaoFiltro(
        chave="bloquear_bateria_trocada",
        tipo="bool",
        rotulo=N_("Calar bateria trocada não original"),
        perfis=frozenset({"iphone"}),
        padrao=False,
    ),
    DefinicaoFiltro(
        chave="bateria_min_pct",
        tipo="int",
        rotulo=N_("Bateria mínima (%)"),
        perfis=frozenset({"iphone"}),
        padrao=None,
        minimo=BATERIA_MIN_LIMITE,
        maximo=BATERIA_MAX_LIMITE,
    ),
    DefinicaoFiltro(
        chave="bloquear_teclado",
        tipo="bool",
        rotulo=N_("Calar teclado, trackpad ou Touch ID com falha"),
        perfis=frozenset({"macbook"}),
        padrao=True,
    ),
    DefinicaoFiltro(
        chave="bloquear_contato_externo",
        tipo="bool",
        rotulo=N_("Calar contato fora da plataforma (WhatsApp ou telefone)"),
        perfis=None,
        padrao=True,
        padrao_por_perfil={"veiculo": False},
    ),
    DefinicaoFiltro(
        chave="bloquear_outro_idioma",
        tipo="bool",
        rotulo=N_("Calar anúncio em italiano"),
        perfis=None,
        padrao=True,
        padrao_por_perfil={"veiculo": False},
    ),
    DefinicaoFiltro(
        chave="bloquear_profissional",
        tipo="bool",
        rotulo=N_("Calar lojas e vendedores profissionais"),
        perfis=None,
        padrao=False,
    ),
)

POR_CHAVE: dict[str, DefinicaoFiltro] = {d.chave: d for d in DEFINICOES}


def definicoes_do_perfil(profile_key: str | None) -> list[DefinicaoFiltro]:
    return [d for d in DEFINICOES if d.aplica_ao_perfil(profile_key)]


def _coagir_valor(defn: DefinicaoFiltro, bruto):
    if defn.tipo == "bool":
        if isinstance(bruto, bool):
            return bruto
        if isinstance(bruto, str):
            baixo = bruto.strip().lower()
            if baixo in ("1", "true", "on", "yes", "sim", "si"):
                return True
            if baixo in ("0", "false", "off", "no", "nao", ""):
                return False
        if isinstance(bruto, (int, float)):
            return bool(bruto)
        return None
    if defn.tipo == "int":
        if bruto in (None, ""):
            return None
        if isinstance(bruto, bool):
            return None
        try:
            valor = int(float(str(bruto).strip()))
        except (ValueError, TypeError, OverflowError):
            return None
        if defn.minimo is not None and valor < defn.minimo:
            return defn.minimo
        if defn.maximo is not None and valor > defn.maximo:
            return defn.maximo
        return valor
    return None


def ler_bruto(texto: str | None) -> dict:
    """Decode `Search.filtros` JSON safely; malformed or empty gives `{}`."""
    if not texto:
        return {}
    try:
        dados = json.loads(texto)
    except (TypeError, ValueError):
        return {}
    return dados if isinstance(dados, dict) else {}


def filtros_efetivos(search, profile_key: str | None = None) -> dict[str, bool | int | None]:
    """Effective filter values for `search`, merging stored overrides onto defaults."""
    perfil = profile_key or getattr(search, "profile_key", None) or "generico"
    salvos = ler_bruto(getattr(search, "filtros", None))
    out: dict[str, bool | int | None] = {}
    for defn in DEFINICOES:
        padrao = defn.valor_padrao(perfil)
        if not defn.aplica_ao_perfil(perfil):
            out[defn.chave] = padrao
            continue
        if defn.chave not in salvos:
            out[defn.chave] = padrao
            continue
        valor = _coagir_valor(defn, salvos[defn.chave])
        out[defn.chave] = valor if (valor is not None or defn.tipo == "int") else padrao
    return out


def serializar_filtros(valores: dict, profile_key: str | None) -> str:
    """Keep only overrides that differ from the profile defaults, as compact JSON."""
    perfil = profile_key or "generico"
    overrides: dict[str, bool | int] = {}
    for defn in definicoes_do_perfil(perfil):
        if defn.chave not in valores:
            continue
        valor = _coagir_valor(defn, valores[defn.chave])
        padrao = defn.valor_padrao(perfil)
        if valor is None:
            continue
        if valor != padrao:
            overrides[defn.chave] = valor
    return json.dumps(overrides, ensure_ascii=False, sort_keys=True) if overrides else ""


def extrair_do_formulario(form, profile_key: str | None) -> str | None:
    """Parse `filtro_<chave>` inputs from a POST form.

    Returns None when the form did not carry the sentinel `filtros_enviados`, so
    partial updates or legacy callers leave `Search.filtros` untouched.
    """
    if form.get("filtros_enviados") != "1":
        return None
    perfil = profile_key or "generico"
    valores: dict[str, bool | int | None] = {}
    for defn in definicoes_do_perfil(perfil):
        campo = f"filtro_{defn.chave}"
        if defn.tipo == "bool":
            valores[defn.chave] = form.get(campo) in ("1", "on", "true", "yes")
        else:
            valores[defn.chave] = form.get(campo, "")
    return serializar_filtros(valores, perfil)


def schema_traducao(profile_key: str | None) -> dict:
    """JSON Schema for translating natural language into valid filters for one profile."""
    props: dict[str, dict] = {}
    for defn in definicoes_do_perfil(profile_key):
        if defn.tipo == "bool":
            props[defn.chave] = {"type": "boolean"}
        elif defn.tipo == "int":
            props[defn.chave] = {"type": "integer"}
    return {"type": "object", "properties": props}


_DESCRICAO_PROMPT = {
    "bloquear_tela": "true para bloquear tela trincada/danificada/trocada, false para aceitar",
    "bloquear_traseira": "true para bloquear vidro traseiro trincado, false para aceitar com teto reduzido",
    "bloquear_camera_face_id": "true para bloquear Face ID ou camera com defeito, false para aceitar",
    "bloquear_bloqueio_apple": "true para bloquear iCloud/operadora/IMEI/MDM, false para aceitar",
    "bloquear_bateria_trocada": "true para bloquear bateria nao original/trocada, false para aceitar",
    "bateria_min_pct": (
        f"numero inteiro ({BATERIA_MIN_LIMITE} a {BATERIA_MAX_LIMITE}) com a saude minima "
        "de bateria exigida (ex: 'bateria acima de 82%' -> 82, 'nao quero abaixo de 85%' -> 85)"
    ),
    "bloquear_teclado": "true para bloquear teclado/trackpad/Touch ID com falha, false para aceitar",
    "bloquear_contato_externo": "true para bloquear anuncios com WhatsApp/telefone/Telegram/Bizum, false para aceitar",
    "bloquear_outro_idioma": "true para bloquear anuncios em italiano, false para aceitar",
    "bloquear_profissional": "true para bloquear lojas/vendedores profissionais, false para aceitar",
}

_SYSTEM_TRADUCAO = (
    "Voce converte preferencias de compra em um objeto JSON usando APENAS as chaves do schema. "
    "Inclua somente as chaves que o texto do usuario realmente mencionar; omita todo o resto."
)


def traduzir_texto(pool, profile_key: str | None, texto: str) -> dict[str, bool | int]:
    """Translate a free-text rule request into validated filter overrides via LLM."""
    limpo = " ".join((texto or "").split())[:500]
    if not limpo:
        return {}
    perfil = profile_key or "generico"
    defs = definicoes_do_perfil(perfil)
    linhas = "\n".join(f"- {d.chave}: {_DESCRICAO_PROMPT.get(d.chave, d.rotulo)}" for d in defs)
    prompt = (
        f"Perfil do produto: {perfil}\n"
        f"Chaves permitidas:\n{linhas}\n\n"
        f"Preferencia do usuario:\n{limpo}\n\n"
        "Devolva APENAS um objeto JSON com as chaves que o usuario pediu."
    )
    resultado, _modelo = pool.complete_json(
        pool.chain_analyze,
        _SYSTEM_TRADUCAO,
        prompt,
        response_schema=schema_traducao(perfil),
        rotulo="traduzir_filtros",
        anuncios=1,
        max_saida=256,
    )
    if not isinstance(resultado, dict):
        return {}
    validado: dict[str, bool | int] = {}
    for defn in defs:
        if defn.chave not in resultado:
            continue
        valor = _coagir_valor(defn, resultado[defn.chave])
        if valor is not None:
            validado[defn.chave] = valor
    return validado


# Human-friendly model chips shown in the search form so users do not need to
# type wildcard patterns by hand. Patterns match `casa_variante` in `portao.py`.
MODELOS_POR_PERFIL: dict[str, tuple[tuple[str, str], ...]] = {
    "iphone": (
        ("iphone_12_pro_[0-9]*", "12 Pro"),
        ("iphone_12_pro_max*", "12 Pro Max"),
        ("iphone_13_mini*", "13 mini"),
        ("iphone_13_[0-9]*", "13"),
        ("iphone_13_pro_[0-9]*", "13 Pro"),
        ("iphone_13_pro_max*", "13 Pro Max"),
        ("iphone_14_[0-9]*", "14"),
        ("iphone_14_plus*", "14 Plus"),
        ("iphone_14_pro_[0-9]*", "14 Pro"),
        ("iphone_14_pro_max*", "14 Pro Max"),
        ("iphone_15_[0-9]*", "15"),
        ("iphone_15_plus*", "15 Plus"),
        ("iphone_15_pro_[0-9]*", "15 Pro"),
        ("iphone_15_pro_max*", "15 Pro Max"),
        ("iphone_16_[0-9]*", "16"),
        ("iphone_16_plus*", "16 Plus"),
        ("iphone_16_pro_[0-9]*", "16 Pro"),
        ("iphone_16_pro_max*", "16 Pro Max"),
        ("iphone_16_e*", "16e"),
        ("iphone_17_[0-9]*", "17"),
        ("iphone_17_pro_[0-9]*", "17 Pro"),
        ("iphone_17_pro_max*", "17 Pro Max"),
        ("iphone_air*", "Air"),
    ),
    "macbook": (
        ("air_m1*", "Air M1"),
        ("air_m2*", "Air M2"),
        ("air_m3*", "Air M3"),
        ("air_m4*", "Air M4"),
        ("air_m5*", "Air M5"),
        ("pro_m1*", "Pro M1"),
        ("pro_m2*", "Pro M2"),
        ("pro_m3*", "Pro M3"),
        ("pro_m4*", "Pro M4"),
        ("pro_m5*", "Pro M5"),
        ("neo_*", "Neo"),
    ),
    "ipad": (
        ("ipad_10*", "iPad 10"),
        ("ipad_11*", "iPad 11"),
        ("ipad_air_5*", "Air 5 (M1)"),
        ("ipad_air_6*", "Air 6 (M2)"),
        ("ipad_air_7*", "Air 7 (M3)"),
        ("ipad_pro_m1*", "Pro M1"),
        ("ipad_pro_m2*", "Pro M2"),
        ("ipad_pro_m4*", "Pro M4"),
        ("ipad_pro_m5*", "Pro M5"),
        ("ipad_mini_7*", "mini 7"),
    ),
    "watch": (
        ("watch_series_10*", "Series 10"),
        ("watch_series_11*", "Series 11"),
        ("watch_ultra_1*", "Ultra 1"),
        ("watch_ultra_2*", "Ultra 2"),
        ("watch_ultra_3*", "Ultra 3"),
    ),
    "rayban": (
        ("rayban_meta_2*", "Meta Gen 2"),
        ("rayban_meta_3*", "Meta Gen 3"),
    ),
}
