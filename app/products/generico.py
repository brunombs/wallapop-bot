"""Generic fallback profile: no catalog, the key comes from what the AI read."""

from __future__ import annotations

import re

from app.i18n import N_
from app.products.base import ProductProfile, register
from app.products.canon import Vocabulario
from app.products.motor import Motor

# Words about condition or sale, not the product; they would split keys.
_RUIDO = frozenset(
    {
        # condition and sale
        "nuevo",
        "nueva",
        "usado",
        "usada",
        "seminuevo",
        "seminueva",
        "semi",
        "precintado",
        "precintada",
        "original",
        "impecable",
        "perfecto",
        "perfecta",
        "oferta",
        "rebajado",
        "chollo",
        "ocasion",
        "oportunidad",
        "urge",
        "urgente",
        "barato",
        "barata",
        "economico",
        "economica",
        "negociable",
        "envio",
        "envios",
        "incluido",
        "incluida",
        "completo",
        "completa",
        "unidad",
        "modelo",
        "version",
        "generacion",
        # connectors
        "de",
        "del",
        "la",
        "el",
        "los",
        "las",
        "en",
        "por",
        "para",
        "y",
        "o",
        # bundled items mentioned in a sentence ("todos los accesorios")
        "todo",
        "toda",
        "todos",
        "todas",
        "accesorios",
        "accesorio",
        "extras",
    }
)
# "con" and "sin" stay: "1tb con lector" and "1tb sin lector" differ in price.

# Synonyms, applied to the accent-free `_`-separated form. Grow the list as
# duplicates show up.
_SINONIMOS: dict[str, str] = {
    "ps5": "playstation_5",
    "ps_5": "playstation_5",
    "play_5": "playstation_5",
    "playstation5": "playstation_5",
    "ps4": "playstation_4",
    "ps_4": "playstation_4",
    "play_station": "playstation",
    "iwatch": "apple_watch",
    "reloj_apple": "apple_watch",
    "reloj_apple_watch": "apple_watch",
    "watch_apple": "apple_watch",
    "rayban": "ray_ban",
    "gafas_meta": "ray_ban_meta",
    "gafas_meta_ray_ban": "ray_ban_meta",
    "gafas_ray_ban_meta": "ray_ban_meta",
    "gafas_rayban_meta": "ray_ban_meta",
    "movil": "smartphone",
    "telefono": "smartphone",
    "television": "tv",
    "televisor": "tv",
    "smart_tv": "tv",
    "wi_fi": "wifi",
    "portatil": "laptop",
    "ordenador_portatil": "laptop",
}
# A key that prefixes a longer phrase needs an entry for the full phrase too, or the
# tail is duplicated. Known gap: "gafas meta rayban".

# Pattern rules that apply to any product.
_REGRAS: tuple[tuple[re.Pattern[str], object], ...] = (
    # "5a generacion", "generacion 5", "5 gen" -> "5"
    (re.compile(r"(?<![a-z0-9])(\d{1,2})_?a?_(?:generacion|gen)(?![a-z0-9])"), r"\1"),
    (re.compile(r"(?<![a-z0-9])(?:generacion|gen)_(\d{1,2})(?![a-z0-9])"), r"\1"),
    # 1 TB == 1024 GB
    (
        re.compile(r"(?<![a-z0-9])(\d{1,2})_?tb(?![a-z0-9])"),
        lambda m: f"{int(m.group(1)) * 1024}gb",
    ),
    (re.compile(r"(?<![a-z0-9])(\d{1,5})_?gb(?![a-z0-9])"), r"\1gb"),
    (re.compile(r"(?<![a-z0-9])(\d{1,3})_?mm(?![a-z0-9])"), r"\1mm"),
    (re.compile(r"(?<![a-z0-9])(\d{1,3})_?pulgadas?(?![a-z0-9])"), r"\1pulgadas"),
)

# Barred from the variant only, since elsewhere they name products ("caja de
# herramientas").
_ACOMPANHA = frozenset(
    {
        "caja",
        "embalaje",
        "precinto",
        "factura",
        "ticket",
        "recibo",
        "manual",
        "garantia",
        "cargador",
        "cable",
        "fuente",
        "funda",
        "protector",
        "pegatina",
        "regalo",
    }
)
# "lector" stays out of this set (PS5 Digital).


# Public base sets reused by specialized open-catalog profiles (e.g. `veiculo`).
SINONIMOS_BASE = _SINONIMOS
REGRAS_BASE = _REGRAS
RUIDO_BASE = _RUIDO
ACOMPANHA_BASE = _ACOMPANHA

# The prefix keeps keys from colliding across profiles.
_MOTOR = Motor(
    prefixo="gen_", vocabulario=Vocabulario(_SINONIMOS, _REGRAS, _RUIDO), acompanha=_ACOMPANHA
)


# Serious defects, matched against the LLM's `defects` list. Deliberately broad:
# missing a deal is cheaper than buying wrong.
_GRAVE_RX = re.compile(
    r"no\s*(enciende|arranca|funciona|da\s*imagen)"
    r"|para\s*piezas|solo\s*piezas|despiece"
    r"|mojad|oxidad|da[ñn]o\s*por\s*agua"
    r"|placa\s*(quemad|estropead)"
    r"|r[ée]plica|clon|copia\s*exacta|\b1:1\b"
    r"|solo\s*(la\s*)?caja"  # box only: classic scam
    r"|solo\s*cambio|permuto\s*solo"  # swap only: the listed price is not a price
)

# (flag, pattern, apply_negation_guard). No guard when the defect is the negation.
_SINAIS: tuple[tuple[str, re.Pattern[str], bool], ...] = tuple(
    (nome, re.compile(padrao), guarda)
    for nome, padrao, guarda in (
        ("pantalla_rota", r"(pantalla|cristal)\s*(rot|rajad|agrietad|estallad)|grieta", True),
        (
            "bateria_degradada",
            r"bater[íi]a\s*(degradad|agotad|para\s*cambiar|mal)"
            r"|salud\s*(de\s*)?bater[íi]a\s*(baja|al\s*[0-7]\d\s*%)",
            True,
        ),
        ("no_funciona_algo", r"no\s*funciona|dej[óo]\s*de\s*funcionar|fall[ao]", True),
        ("sin_cargador", r"sin\s*cargador|no\s*incluye\s*cargador", False),
        ("precintado_o_garantia", r"precintad|sin\s*abrir|garant[íi]a|factura", True),
    )
)
# Points per flag.
_PESOS = {
    "pantalla_rota": -10,
    "bateria_degradada": -8,
    "no_funciona_algo": -8,
    "sin_cargador": -2,
    "precintado_o_garantia": 3,
}
# A negation right before a signal flips it: "nunca tuvo la pantalla rota".
_NEGACAO_RX = re.compile(r"\b(no|nunca|sin|jam[áa]s|cero)\b")
# How many characters back a negation still applies.
_JANELA_NEGACAO = 25

# The AI cannot price repairs, so it is only asked whether the product works
# fully, partially or not at all.
_IMPACTO: dict[str, int] = {
    "nenhum": 0,
    "estetico": -4,
    "limita_uso": -12,
    "nao_funciona": -30,
}


def _afirmado(rx: re.Pattern[str], texto: str, guarda: bool) -> bool:
    """The signal appears without a negation right before it."""
    for m in rx.finditer(texto):
        if not guarda:
            return True
        if not _NEGACAO_RX.search(texto[max(0, m.start() - _JANELA_NEGACAO) : m.start()]):
            return True
    return False


def _text_flags(texto: str) -> list[str]:
    """Value signals found in the seller's title and full description."""
    t = (texto or "").lower()
    flags: list[str] = []
    for nome, rx, guarda in _SINAIS:
        # Avoid counting a flag twice if it gains a second pattern.
        if nome not in flags and _afirmado(rx, t, guarda):
            flags.append(nome)
    return flags


def _score_penalty(ext: dict) -> float:
    total = float(sum(_PESOS.get(f, 0) for f in ext.get("flags") or []))
    return total + _IMPACTO.get(str(ext.get("impacto_funcional") or "").lower(), 0)


_PROMPT_RULES = """\
- Este perfil aceita QUALQUER produto eletronico de consumo (tablet, console, TV, \
relogio, oculos, audio, foto, informatica). `is_target`: false so para acessorio \
vendido sozinho (funda, protector, cable, cargador, mando avulso), peca avulsa, \
servico, veiculo e imovel.
- Os anuncios estao em ESPANHOL. Leia os termos como um comprador espanhol leria.
- `marca`: o fabricante, uma palavra quando possivel (apple, sony, samsung, meta, \
lg, xiaomi). Omita se nao der para saber.
- `modelo`: o produto comercial COM a geracao ou a versao, como o vendedor o chama. \
Ex: "ipad air 5", "playstation 5 slim", "apple watch series 10", "galaxy s24 ultra".
- `variante`: SO a configuracao que muda o preco dentro do MESMO modelo, ex: \
"256gb wifi", "1tb con lector", "46mm gps". Omita se o anuncio nao disser.
- ATENCAO, o erro mais caro deste perfil: a GERACAO pertence ao `modelo`, NUNCA a \
`variante`. "iPad Air 5" e "iPad Air 4" sao produtos de precos diferentes. Escreva \
modelo="ipad air 5" e variante="256gb", jamais modelo="ipad air" e \
variante="5a generacion 256gb".
- NAO invente `variante`. Se o vendedor nao disser a capacidade, o tamanho ou a \
conectividade, OMITA o campo. Os campos estruturados do Wallapop sao preenchidos \
pelo vendedor e PODEM estar errados: titulo e descricao mandam.
- `variante` NAO repete a marca nem o modelo, e NUNCA e uma chave: escreva o \
atributo ("grafito", "256gb"), jamais algo como "gen_sony_playstation_5_1tb".
- O que ACOMPANHA a venda nao e `variante`: caja, factura, garantia, cargador e \
"todos los accesorios" ficam FORA dela. `variante` e o que o produto E.
- RED FLAGS que voce DEVE procurar (em espanhol no anuncio): "no enciende", \
"para piezas", "solo caja" (vende so a caixa), "replica"/"clon", cuenta o iCloud \
bloqueado, IMEI reportado, "solo cambio"/"permuto" (so troca, nao vende), \
"reservado", loja profissional disfarcada de particular.
- `impacto_funcional`: o que os defeitos citados fazem com o USO do produto. \
"nenhum" = nada declarado; "estetico" = so aparencia (aranazo, marca de uso); \
"limita_uso" = funciona com limitacao (um puerto falha, bateria dura pouco); \
"nao_funciona" = no enciende, para piezas, bloqueado em conta que o vendedor \
nao tem. Julgue so pelo que esta escrito, nao estime custo de conserto.
- `defects`: liste com a palavra do vendedor."""

_EXTRA_FIELDS = {
    "marca": {"type": "string"},
    "modelo": {"type": "string"},
    "variante": {"type": "string"},
    "impacto_funcional": {
        "type": "string",
        "enum": ["nenhum", "estetico", "limita_uso", "nao_funciona"],
    },
}

PROFILE = ProductProfile(
    key="generico",
    display_name=N_("Produtos (geral)"),
    noun="produto",
    prompt_rules=_PROMPT_RULES,
    extra_fields=_EXTRA_FIELDS,
    build_keys=_MOTOR.build_keys,
    label=_MOTOR.label,
    corroborate=_MOTOR.corroborate,
    grave_defect_rx=_GRAVE_RX,
    text_flags=_text_flags,
    score_penalty=_score_penalty,
    # No title-based scope filter: wrongly dropping a good listing is irreversible,
    # while the AI still rejects accessories with `is_target=false`.
    out_of_scope=lambda _t: False,
    # Open catalog: feed known keys back to the AI.
    afirma_chaves_conhecidas=True,
    spec_props=("brand", "model", "storage_capacity", "color", "condition"),
    # This profile covers cheap items, so only symbolic prices are filtered.
    ref_price_floor_eur=10,
)

register(PROFILE)
