"""Perfil de produto: MacBook (Wallapop, Apple Silicon apenas).

O MECANISMO veio do perfil equivalente da OLX (catalogo de chips com chaves
canonicas ex: air_m1_8_256, corroboracao com eco, recusa contraditoria). O que
muda aqui e o ESCOPO e a plataforma: Intel esta fora por decisao (secao 2 da
spec), entao toda a maquinaria de ano Intel da OLX morre e o Intel vira
refutacao mais descarte deliberado; o vocabulario dos sinais e ESPANHOL (quem
escreve o anuncio e um vendedor espanhol); e o formulario do Wallapop oferece
valores exatos, nao faixas de filtro.

O catalogo e aberto para o futuro no espirito do perfil iPhone: M6, M7... (com
ou sem sufixo _pro/_max) sao aceitos como chips reais por regra
(_M_FUTURO_RX), herdando a config base da ultima geracao conhecida.

A regua de defeito e POR PERFIL de proposito: tela trincada ("pantalla rota")
CONDENA um MacBook (troca cara), ao contrario do iPhone, onde e oportunidade
(a licao registrada em base.py da OLX).

Os catalogos, regexes e pesos abaixo vem do brief da tarefa (T1.8) e estao
preservados como foram escritos, porque eles sao a fonte.
"""
from __future__ import annotations

import re

from app.products.base import ProductProfile, register

# --- Catalogo (dados da OLX com o M-series intacto; Intel fora) --------------

FAMILIES = {"air", "pro", "macbook", "neo"}   # "macbook" = 12" ou nao identificado

# Chips Apple Silicon aceitos nominalmente. Deixou de ser so M-series com o
# MacBook Neo (marco/2026), primeiro Mac a usar um chip da linha A do iPhone.
# O M1 Ultra NAO esta aqui de proposito: Ultra e chip de Mac Studio/Mac Pro e
# nunca foi vendido em notebook nenhum.
APPLE_CHIPS = {
    "m1", "m1_pro", "m1_max",
    "m2", "m2_pro", "m2_max",
    "m3", "m3_pro", "m3_max",
    "m4", "m4_pro", "m4_max",
    "m5", "m5_pro", "m5_max",
    "a18_pro",                                # MacBook Neo (2026)
}

# Grafias que caem num chip canonico. "a18" sozinho so pode ser o Neo (a Apple
# nunca vendeu Mac com A18 sem o "Pro"), e sem este alias a corroboracao, que
# degrada "m1_pro" para "m1" quando o texto nao confirma o sufixo, produziria
# um "a18" invalido e o anuncio ficaria sem chave.
_CHIP_ALIASES = {"a18": "a18_pro", "a18pro": "a18_pro"}

# Ano de lancamento por chip: o chip JA define a geracao, entao o ano e
# deterministico (nao depende do vendedor informar).
CHIP_YEAR = {
    "m1": 2020, "m1_pro": 2021, "m1_max": 2021,
    "m2": 2022, "m2_pro": 2023, "m2_max": 2023,
    "m3": 2023, "m3_pro": 2023, "m3_max": 2023,
    "m4": 2024, "m4_pro": 2024, "m4_max": 2024,
    "m5": 2025, "m5_pro": 2026, "m5_max": 2026,
    "a18_pro": 2026,
}

# Opcoes de RAM e SSD que a Apple REALMENTE vendeu, por chip (tabela da OLX,
# ADR 0022). Serve para recusar o impossivel: foi "64 GB ou maior" lido como
# valor exato que fabricou o MacBook Air M1 de 64 GB e a variante fantasma
# air_m1_8_128. Chip ausente daqui nao e validado (e o caso dos chips futuros):
# ausencia e permissiva de proposito, recusar anuncio legitimo e pior do que
# aceitar um raro.
CHIP_CONFIGS = {   # RAM (GB), SSD (GB) que a Apple REALMENTE vendeu (tabela da OLX)
    "m1":      ({8, 16},               {256, 512, 1024, 2048}),
    "m1_pro":  ({16, 32},              {512, 1024, 2048, 4096, 8192}),
    "m1_max":  ({32, 64},              {512, 1024, 2048, 4096, 8192}),
    "m2":      ({8, 16, 24},           {256, 512, 1024, 2048}),
    "m2_pro":  ({16, 32},              {512, 1024, 2048, 4096, 8192}),
    "m2_max":  ({32, 64, 96},          {1024, 2048, 4096, 8192}),
    "m3":      ({8, 16, 24},           {256, 512, 1024, 2048}),
    "m3_pro":  ({18, 36},              {512, 1024, 2048, 4096}),
    "m3_max":  ({36, 48, 64, 96, 128}, {512, 1024, 2048, 4096, 8192}),
    "m4":      ({16, 24, 32},          {256, 512, 1024, 2048}),
    "m4_pro":  ({24, 48},              {512, 1024, 2048, 4096}),
    "m4_max":  ({36, 48, 64, 128},     {1024, 2048, 4096, 8192}),
    "m5":      ({16, 24, 32},          {512, 1024, 2048, 4096}),
    "m5_pro":  ({24, 48, 64},          {1024, 2048, 4096}),
    "m5_max":  ({36, 48, 64, 128},     {2048, 4096, 8192}),
    "a18_pro": ({8},                   {256, 512}),
}

# Configuracao base (RAM GB, SSD GB) por chip, usada quando o anuncio nao
# informa. Precisa ser uma config que EXISTE em CHIP_CONFIGS: um teste garante
# isso, porque a base errada nao e um chute inofensivo, ela fabrica a variante
# inteira (o m5_pro da OLX nasceu com 512 GB por analogia com o m4_pro, e 21
# anuncios formaram a mediana de um produto que a Apple vende a partir de 1 TB).
_BASE_CONFIG = {
    "m1": (8, 256), "m2": (8, 256), "m3": (8, 256),
    "m4": (16, 256), "m5": (16, 512),
    "m1_pro": (16, 512), "m2_pro": (16, 512), "m3_pro": (18, 512),
    "m4_pro": (24, 512), "m5_pro": (24, 1024),
    "m1_max": (32, 512), "m2_max": (32, 1024), "m3_max": (36, 1024),
    "m4_max": (36, 1024), "m5_max": (36, 2048),
    "a18_pro": (8, 256),
}

# Polegadas que a Apple realmente vendeu em notebook. Serve de degrau de
# arredondamento e de recusa: 99 nao e uma configuracao rara, e dado errado.
_POLEGADAS = (12, 13, 14, 15, 16)

# Polegada BASE por familia, usada quando o anuncio nao declara. A mais barata
# de cada familia, mesma regua conservadora do `_BASE_CONFIG`: se o preco e bom
# no pior caso, e bom de verdade.
_BASE_POLEGADA = {"air": 13, "pro": 14, "macbook": 12, "neo": 13}

_SSD_SOLO = {128, 256, 512, 1024, 2048}


def polegadas_validas(family: str | None, chip: str | None) -> tuple[int, ...] | None:
    """Telas que a Apple vendeu para aquele chip naquela familia, da menor
    para a maior, ou None quando nao ha como saber (chip futuro, sem chip).

    Medido no acervo (06/12/2026): o MacBook Pro com M1 ou M2 comum, que so
    existiu em 13", saia com chave de 14" porque a base da familia "pro" e 14.
    Eram 59 anuncios do Pro M1 13" numa variante `pro_m1_14pol_8_256` que nao
    e produto nenhum, e o aviso dizia 14" de um 13".
    """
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


# Polegada que o VENDEDOR escreveu: numero de tela com marca de polegada
# ("14\"", "14,2 pulgadas", "16''") ou colado no nome ("MacBook Pro 14 M1").
# O "16GB" e o "iPhone 14" nao casam: o primeiro tem unidade de memoria, o
# segundo nao tem marca nem vem depois de "macbook pro/air".
_POL_MARCA = (r"(?:\s*(?:\"|”|“|''|'|’|´|&#34;)|\s*(?:pulgadas?|pulg\b|inch(?:es)?\b"
              r"|in\b|pol(?:egadas)?\b))")
_POL_TEXTO_RX = re.compile(
    rf"\b(1[2-6])(?:[.,]\d)?{_POL_MARCA}"
    r"|\bmac\s*book\s+(?:pro|air)\s*\(?(1[2-6])(?:[.,]\d)?\)?(?!\s*(?:gb|g\b|tb|/|\d))"
    # "MacBook Pro M1 Pro (14) Plata": numero sozinho entre parenteses
    r"|\(\s*(1[2-6])(?:[.,]\d)?\s*\)"
)


# "14 o 16 pulgadas": a marca so esta no segundo numero, e ler 16 ali seria
# inventar (anuncio de loja que descreve a linha inteira).
_POL_ALTERNATIVA_RX = re.compile(rf"\b1[2-6]\s*(?:o|y|ó|/|-)\s*1[2-6](?:[.,]\d)?{_POL_MARCA}")


def polegada_do_texto(texto: str) -> int | None:
    """A polegada que o texto declara, ou None se nao declara ou se declara
    duas diferentes ("tengo el 14 y el 16")."""
    texto = (texto or "").lower()
    if _POL_ALTERNATIVA_RX.search(texto):
        return None
    achadas = {int(next(g for g in grupos if g))
               for grupos in _POL_TEXTO_RX.findall(texto)}
    return achadas.pop() if len(achadas) == 1 else None

# --- Futuro por regra (a diferenca nova, no espirito do iPhone) --------------
# A Apple lanca um chip M por ano. m6, m7... (com ou sem _pro/_max) casam a
# regra e sao ACEITOS como chips reais; CHIP_CONFIGS nao os valida (permissivo)
# e a config base e herdada da ultima geracao conhecida.
_M_FUTURO_RX = re.compile(r"^m([6-9]|\d{2})(?:_(pro|max))?$")
_GERACAO_MAX_CONHECIDA = 5


def normalize_chip(chip: str | None) -> str | None:
    """Grafia livre -> chip canonico, "intel", ou None.

    Igual a OLX (strip, aliases, APPLE_CHIPS), com duas diferencas:

    1. m6+/m6_pro/m6_max casam _M_FUTURO_RX e sao aceitos como reais;
    2. intel/i3/i5/i7/i9/core devolvem "intel" (para a refutacao e o descarte
       deliberado; "intel" nunca vira chave neste catalogo).
    """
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
    """Config base (RAM, SSD) do chip; futuro herda da ultima geracao.

    m6 -> base do m5, m6_pro -> do m5_pro, m6_max -> do m5_max. Quando a Apple
    mudar a base numa geracao nova, a correcao e UMA linha em _BASE_CONFIG.
    """
    if chip in _BASE_CONFIG:
        return _BASE_CONFIG[chip]
    m = _M_FUTURO_RX.match(chip or "")
    sufixo = f"_{m.group(2)}" if m and m.group(2) else ""
    return _BASE_CONFIG[f"m{_GERACAO_MAX_CONHECIDA}{sufixo}"]


def familia_valida(chip: str | None, family: str | None) -> bool:
    """O chip existiu naquela familia? (OLX catalog.py, ADR 0022)

    Derivada em vez de tabelada, para nao precisar de manutencao: chip com
    sufixo Pro/Max so foi vendido em MacBook Pro, e o A18 Pro so no Neo.
    air_m1_max_64_1024 nao e um produto raro, e uma contradicao.

    O sufixo Ultra e um caso a parte: nunca existiu em NENHUM notebook,
    inclusive "pro" (M1 Ultra e chip de Mac Studio/Mac Pro). A checagem
    continua recusando, mesmo com o Ultra fora de APPLE_CHIPS, por defesa em
    profundidade.
    """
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
    """(ram_ok, ssd_ok) para o chip. Valor None ou chip sem tabela = valido.

    Nao decide o que fazer com o invalido: quem decide e a corroboracao, que
    trata valor impossivel como valor nao provado e deixa cair na config base.
    Chip futuro nao tem tabela e passa permissivo, de proposito.
    """
    tabela = CHIP_CONFIGS.get(chip or "")
    if tabela is None:
        return True, True
    rams, ssds = tabela
    return (ram_gb is None or ram_gb in rams), (ssd_gb is None or ssd_gb in ssds)


def _to_int(value) -> int | None:
    """Coercao defensiva: o LLM as vezes devolve numeros como string."""
    if value is None or isinstance(value, bool):
        return None
    try:
        return int(float(value))
    except (ValueError, TypeError, OverflowError):
        return None


def _snap_polegada(valor) -> int | None:
    """Polegada declarada -> degrau real, ou None se for absurda.

    Diferente do `_snap_ssd`, que arredonda sempre: aqui um valor longe de
    qualquer degrau real (99) e dado errado, e assumir a base e melhor do que
    fabricar a variante `pro_m1_pro_99pol` e torna-la a referencia de si mesma.
    """
    n = _to_int(valor)
    if n is None:
        return None
    mais_perto = min(_POLEGADAS, key=lambda p: abs(p - n))
    return mais_perto if abs(mais_perto - n) <= 1 else None


# --- Chaves (sem o ramo Intel da OLX) ----------------------------------------

def build_variant_key(
    family: str | None, chip: str | None, ram_gb: int | None,
    ssd_gb: int | None, screen_inches=None,
) -> tuple[str | None, list[str]]:
    """Chave canonica + o que foi assumido: {family}_{chip}_{pol}pol_{ram}_{ssd}.

    Ex: pro_m1_pro_14pol_16_512. A polegada entrou na chave porque 14" e 16"
    M1 Pro dividiam `pro_m1_pro_16_512` e a mediana do 14" saia inflada pelo
    16", que e mais caro. O sufixo `pol` NAO e enfeite: `16` ja significa RAM
    nesta chave, e um numero solto a mais seria ambiguo para quem le.

    A polegada assumida NAO entra em `assumed` de proposito. `assumed` custa
    -4 no score (`compute_pre_score`), e a polegada quase nunca e declarada:
    soma-la ali empurraria -4 em praticamente todo MacBook e mudaria o
    significado de uma penalidade que ja existia, sem ninguem pedir.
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
        # Tela que aquele chip nunca teve ("M1 Pro 13") e dado errado: vale a
        # base do chip, a menor tela que ele teve, como na RAM impossivel.
        pol = validas[0]
    pol = pol or _BASE_POLEGADA.get(fam, 13)
    return f"{fam}_{c}_{pol}pol_{ram_gb}_{ssd_gb}", assumed


def build_fallback_key(family: str | None, chip: str | None) -> str | None:
    """Chave ampla (sem RAM/SSD) para quando faltam comparaveis exatos."""
    fam = (family or "").strip().lower()
    if fam not in FAMILIES:
        return None
    c = normalize_chip(chip)
    if c is None or c == "intel":
        return None
    return f"{fam}_{c}"


def is_ambiguous(variant_key: str | None) -> bool:
    """Sempre False: nao ha mais Intel sem ano, a unica ambiguidade da OLX
    morreu com o corte."""
    return False


def variant_label(variant_key: str | None) -> str:
    """Rotulo humano da variante para as notificacoes (sem o ramo Intel)."""
    if not variant_key:
        return "modelo nao identificado"
    parts = variant_key.split("_")
    fam = {
        "air": "MacBook Air", "pro": "MacBook Pro",
        "macbook": "MacBook", "neo": "MacBook Neo",
    }.get(parts[0], "MacBook")
    rest = parts[1:]
    label = fam
    pol = None
    if rest:
        chip_key = rest[0]
        label += f" {rest[0].upper()}"
        rest = rest[1:]
        # m1_pro vira ["m1", "pro", ...]: junta o sufixo do chip
        if rest and rest[0] in ("pro", "max"):
            chip_key = f"{chip_key}_{rest[0]}"
            label += f" {rest[0].capitalize()}"
            rest = rest[1:]
        # A polegada vem logo depois do chip na chave (pro_m1_pro_14pol_16_512)
        if rest and rest[0].endswith("pol"):
            pol = rest[0].removesuffix("pol")
            rest = rest[1:]
        # o ano do Apple Silicon e deterministico pelo chip; chip futuro nao
        # tem ano em CHIP_YEAR e sai sem parentese
        year = CHIP_YEAR.get(chip_key)
        if year:
            label += f" ({year})"
    if pol:
        label += f' {pol}"'
    if len(rest) >= 2:
        label += f" {rest[0]}GB/{rest[1]}GB"
    return label


# --- Prompt ------------------------------------------------------------------

def _chip_humano(chip: str) -> str:
    """m5_pro -> "M5 Pro": a grafia que o vendedor usa no anuncio."""
    return " ".join(p.capitalize() if len(p) > 2 else p.upper() for p in chip.split("_"))


def _frase_chips_reais(chips=None, anos=None) -> str:
    """Lista os chips do catalogo com o ano, para o prompt AFIRMAR que existem.

    Derivada e nao escrita a mao: o chip que entrar em APPLE_CHIPS passa a ser
    afirmado sozinho. A prosa modelo a modelo (o paragrafo do Neo na OLX) so
    protege o modelo que alguem lembrou de citar (ADR 0018).

    Estoura com KeyError se faltar o ano: melhor quebrar no teste do que
    mandar um chip sem data para a IA e descobrir meses depois.
    """
    chips = APPLE_CHIPS if chips is None else chips
    anos = CHIP_YEAR if anos is None else anos
    return ", ".join(
        f"{_chip_humano(c)} ({anos[c]})" for c in sorted(chips, key=lambda c: (anos[c], c))
    )


# A IA de lote foi treinada antes do M4 e recusa em BLOCO: na OLX isso custou
# 388 anuncios e 24 lotes com 80-100% de recusa (ADR 0019). Listar o chip no
# campo `chip` nao basta: o prompt AFIRMA que ele existe.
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
- `positives`: factura, garantia, AppleCare, caja, precintado, ciclos baixos de \
bateria, cargador original.
- `battery_cycles`: numero de ciclos se citado. `screen_inches`: 13/14/15/16 se \
citado. Omita o que nao souber; NAO invente."""

_EXTRA_FIELDS = {
    "family": {"type": "string", "enum": ["air", "pro", "macbook", "neo", "unknown"]},
    "chip": {"type": "string"},
    "ram_gb": {"type": "integer"},
    "ssd_gb": {"type": "integer"},
    "screen_inches": {"type": "number"},
    "battery_cycles": {"type": "integer"},
}


def _build_keys(data: dict):
    """data extraida -> (variant_key, fallback_key, specs assumidas).

    Intel identificado com conviccao devolve (None, None, []): silencio
    deliberado, como o iPhone 12. Fora do corte e decisao, nao catalogo
    incompleto.
    """
    variant, assumed = build_variant_key(
        data.get("family"), data.get("chip"), data.get("ram_gb"),
        data.get("ssd_gb"), data.get("screen_inches"),
    )
    fallback = build_fallback_key(data.get("family"), data.get("chip"))
    return variant, fallback, assumed


# --- Corroboracao textual (ADR 0008 da OLX) ----------------------------------
# A regra: a chave de variante (que decide COM QUEM o preco e comparado) so usa
# specs com evidencia. O chip exige a palavra do vendedor; RAM/SSD aceitam
# tambem o campo estruturado; e o que nao se prova cai para a config base (a
# mais barata): se o preco e bom no pior caso, e bom de verdade.
#
# Diferenca de plataforma: o formulario do Wallapop oferece valores EXATOS
# (`storage_capacity: "512gb"`), nao faixas de filtro como a OLX ("ate 128 GB",
# "64 GB ou maior"). O `_sem_faixas`/`_FAIXA_RX` daquele perfil NAO e portado,
# porque nao ha rotulo de faixa a apagar; o eco continua obrigatorio porque o
# campo e preenchido pelo vendedor e mente (ADR 0022).

_INTEL_RX = re.compile(r"\b(intel|core|i[3579])\b")
# Mac ate 2020 = era Intel. Mantida SO como evidencia de refutacao: nunca
# monta chave (a maquinaria de ano Intel da OLX morreu com o corte).
_INTEL_YEAR_RX = re.compile(r"\b(200[6-9]|201[0-9]|2020)\b")
_NEO_RX = re.compile(r"\bneo\b")
# Alegacao de M-series no texto. O \d? aceita M10+ no futuro.
_M_CHIP_RX = re.compile(r"\bm[1-9]\d?\b")

# "10-core CPU", "8 core GPU": e assim que a Apple descreve o Apple SILICON, e
# _INTEL_RX casava com esse "core" achando que era Intel Core. Um MacBook Air
# M5 lacrado chegou a ser refutado como Mac Intel por causa disso (ADR 0022).
_NCORE_RX = re.compile(r"\b\d+\s*-?\s*core\b")


def _sem_ncore(texto: str) -> str:
    """Tira "N-core" antes de procurar sinal de Intel. "Core 2 Duo" e
    "Core i5" continuam valendo, que sao os usos que realmente indicam Intel."""
    return _NCORE_RX.sub(" ", texto)


def _snap_ssd(n: int) -> int:
    """Normaliza para o degrau canonico: o LLM devolve 1000 p/ "1TB" e 500 p/
    "512GB", o que fragmentava a base (air_m3_16_1000 e air_m3_16_1024 eram
    variantes DIFERENTES, cada uma sem amostras para ter mediana)."""
    return min(_SSD_SOLO, key=lambda s: abs(s - n))


def _chip_evidence(chip: str | None, strong: str, weak: str) -> tuple[str | None, str]:
    """(chip_efetivo, nivel de evidencia: text | props | none).

    Para M-series com sufixo (m1_pro), o sufixo tambem precisa de eco, senao
    degrada para o chip base corroborado (a variante mais barata provavel).
    """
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
    # O degradado volta ao CANONICO pelo alias antes de entrar no efetivo:
    # para "a18_pro" o base cru e "a18", que nao e chave do catalogo, e os
    # guardas do Neo liam esse "a18" como contradicao (mais informacao no
    # anuncio matava a chave, probe da revisao da T1.8). M-series nao muda
    # (m1_pro -> m1 ja e canonico).
    degradado = _CHIP_ALIASES.get(base, base)
    if re.search(rf"\b{base}\b", strong):
        if c == base or re.search(rf"\b{base}[\s\-]*{c.split('_', 1)[1]}\b", strong):
            return c, "text"
        return degradado, "text"  # "M1 Pro" alegado, so "M1" no texto: fica o M1
    if re.search(rf"\b{base}\b", weak):
        return (c if c == base else degradado), "props"
    return None, "none"


# O numero SOLTO de SSD ("512" sem "gb" ao lado) e o unico eco deste perfil que
# nao exige unidade nenhuma, e por isso e o unico que colide com dinheiro:
# 256/512/1024 sao precos plausiveis de MacBook no Wallapop, e "lo vendo por 512
# euros" provava um SSD de 512 GB (achado F4 da revisao T1.22). O estrago nao e
# so o rotulo: a spec do campo estruturado, que MENTE (ADR 0022), fica lavada
# pelo PRECO, o anuncio entra na cesta do 512 e passa a ser medido contra uma
# mediana mais cara, o que infla o desconto e produz alerta falso.
#
# Duas guardas, no espirito da lista de ruido do perfil Watch: nada de moeda ou
# de unidade estranha DEPOIS do numero, e nada de palavra de preco ANTES dele. O
# iPhone nao precisa disso (la o eco exige "gb"), e o eco legitimo do MacBook
# tambem nao perde nada: "512gb", "8/512" e "ssd de 512" seguem provando.
_RUIDO_APOS_SSD = (
    r"(?!\s*(?:€|\$|(?:eur|euros?|pavos|d[oó]lares?|dias?|semanas?|meses?"
    r"|a[nñ]os?|ciclos?|unidades?|piezas?|fotos?|km|cm|mm|wh|mah|nits?|hz)\b))"
)
# Cada lookbehind e de largura fixa, que e o que o `re` exige: por isso sao
# quatro assercoes separadas em vez de uma alternancia.
_PRECO_ANTES_SSD = (
    r"(?<!\bpor\s)(?<!\bprecio\s)(?<!\bprecio:\s)(?<!\ben\s)"
)


def _ssd_solto_rx(valor: int) -> "re.Pattern[str]":
    return re.compile(rf"{_PRECO_ANTES_SSD}\b{valor}\b{_RUIDO_APOS_SSD}")


def _num_evidence(value, strong: str, weak: str, is_ssd: bool) -> int | None:
    """RAM/SSD: devolve o valor CANONICO se houver eco ("16gb", "8/256",
    "512" solto p/ SSD, "1tb"), senao None.

    Aqui nao ha `_sem_faixas`: os campos do Wallapop sao exatos, nao rotulos
    de faixa como na OLX (ver o comentario da secao).
    """
    try:
        n = int(float(value))
    except (TypeError, ValueError):
        return None
    canon = _snap_ssd(n) if is_ssd else n
    # o eco pode estar no formato do LLM (1000) ou no canonico (1024)
    for v in {n, canon}:
        if re.search(rf"\b{v}\s*gb?\b", strong) or re.search(rf"\b{v}\s*gb?\b", weak):
            return canon
        if re.search(rf"\b\d{{1,2}}\s*/\s*{v}\b|\b{v}\s*/\s*\d{{3,4}}\b", strong):
            return canon  # formato "8/256"
        if is_ssd and v in _SSD_SOLO and _ssd_solto_rx(v).search(strong):
            return canon  # 256/512 soltos nao sao ano nem tela (nem preco)
    if is_ssd and canon in (1024, 2048) and re.search(
        rf"\b{canon // 1024}\s*tb\b", strong
    ):
        return canon
    return None


_CHIP_NO_TEXTO_RX = re.compile(r"\bm([1-9]\d?)(?:[\s\-]*(pro|max))?\b")
_FAMILIA_NO_TEXTO_RX = re.compile(r"\bmac\s*book\s+(pro|air)\b")


def _chip_do_texto(strong: str) -> str | None:
    """O chip que o vendedor escreveu, quando ele so escreveu UM.

    "M1" e "M1 Pro" no mesmo texto contam como um so (o mais especifico);
    duas geracoes ("M1, mas melhor que o M2") ou dois sufixos nao decidem.
    """
    achados = set(_CHIP_NO_TEXTO_RX.findall(strong))
    geracoes = {g for g, _ in achados}
    sufixos = {s for _, s in achados if s}
    if len(geracoes) != 1 or len(sufixos) > 1:
        return None
    chip = f"m{geracoes.pop()}" + (f"_{sufixos.pop()}" if sufixos else "")
    return normalize_chip(chip)


def _preencher_do_texto(data: dict, strong: str) -> dict:
    """Chip e familia que a IA omitiu e o vendedor escreveu.

    Medido no acervo (06/12/2026): 67 MacBooks analisados com o chip no
    TITULO ("MacBook Pro M1 Pro (14)") e `chip` vazio na extracao, entao sem
    chave, sem nota e sem aviso. So PREENCHE o que faltou; o que a IA disse
    continua passando pela corroboracao normal.
    """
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


def _corroborate(data: dict, strong: str, weak: str) -> tuple[dict, dict]:
    strong = (strong or "").lower()
    weak = (weak or "").lower()
    data = _preencher_do_texto(data, strong)
    eff = dict(data)
    ev: dict = {}

    chip, chip_ev = _chip_evidence(data.get("chip"), strong, weak)
    eff["chip"] = chip
    ev["chip"] = chip_ev
    # O chip que o CATALOGO nao conhece, preservado num campo PARALELO do
    # efetivo. Sem isto o aviso de chip novo (ADR 0018) era codigo morto:
    # `_chip_evidence` devolve None tanto para "M3 que ninguem confirmou"
    # quanto para "M5 Ultra que nao existe na lista", e o payload efetivo (que
    # e o que o hook `unknown_spec` recebe, ver base.py) perdia a diferenca
    # entre os dois. O chip novo sumia calado, que e exatamente o que aquele
    # ADR existe para impedir.
    #
    # PARALELO, e nao no lugar do `chip`: nenhuma chave pode nascer daqui.
    # `build_keys` le `chip`, que continua None, entao o anuncio segue sem
    # variante e sem entrar na base de referencia. O campo so fala com o
    # painel.
    bruto = (data.get("chip") or "").strip().lower()
    if bruto and bruto != "unknown" and normalize_chip(bruto) is None:
        eff["chip_desconhecido"] = bruto
    if chip_ev == "props":
        # Chip so no campo estruturado = o cenario exato do bug original da
        # OLX ("M1" auto-preenchido num Intel). Mesma regua: <= 0.4.
        ev["confidence_cap"] = 0.4
        # E quando o texto do vendedor CONTRADIZ o campo, apontando Intel (i5,
        # i7, "Core", ou ano ate 2020), o campo perde e o anuncio fica sem
        # chip. Na OLX eram os 16 MacBook Air Intel que viviam em air_m1_8_128
        # e envenenariam a variante boa do M1 (ADR 0022). Sem chip nao ha
        # chave: melhor mudo do que pontuar um Air Intel contra a mediana do
        # M1, que e o dobro.
        #
        # A trava do _M_CHIP_RX e o que separa os dois casos que parecem um
        # so: texto que nao cita Apple Silicon nenhum (e Intel mesmo) de texto
        # que cita OUTRO M-series (o LLM antigo lia "M4" e devolvia m3, e sem
        # esta trava um Air M5 lacrado era refutado como se fosse de 2017).
        if (
            chip not in (None, "intel")
            and not _M_CHIP_RX.search(strong)
            and (_INTEL_RX.search(_sem_ncore(strong)) or _INTEL_YEAR_RX.search(strong))
        ):
            eff["chip"] = None
            ev["chip"] = "none"
            ev["chip_refutado"] = chip

    # O titulo mentiroso ("Macbook Air M1 2015 core i5"): o eco de "m1" na
    # palavra do vendedor virava evidencia forte e nada confrontava com o "i5"
    # do MESMO texto. Quando o vendedor alega Apple Silicon e o proprio texto
    # traz sinal EXPLICITO de Intel (i3/i5/i7/i9, "Core" fora de "N-core"), os
    # dados se contradizem: sem chave e melhor do que pontuar um Intel contra
    # a mediana do M1. Ano antigo sozinho NAO refuta, de proposito: "M2 con
    # garantia hasta 2020" derrubaria anuncio legitimo (limitacao registrada
    # na auditoria da OLX).
    if (
        ev.get("chip") == "text"
        and eff.get("chip") not in (None, "intel")
        and _INTEL_RX.search(_sem_ncore(strong))
    ):
        ev["chip_refutado"] = eff["chip"]
        eff["chip"] = None
        ev["chip"] = "none"

    # O Neo so existe com A18 Pro, entao dizer "MacBook Neo" no texto JA e
    # evidencia do chip: sem isto, "MacBook Neo 256gb precintado" (que e como
    # a maioria anuncia) ficaria sem chip corroborado e portanto sem chave.
    if (data.get("family") or "").strip().lower() == "neo" and _NEO_RX.search(strong):
        if eff.get("chip") is None and not _M_CHIP_RX.search(strong):
            # PREENCHE o que faltava, nunca sobrescreve. E nao vale quando o
            # texto tambem alega um M-series: ai "neo" pode ser spam de
            # palavra-chave e o anuncio iria para a mediana do Neo, que e
            # outro produto e outro preco.
            eff["chip"] = "a18_pro"
            ev["chip"] = "text"
        elif eff.get("chip") not in (None, "a18_pro"):
            # Extracao que se contradiz: nao existe Neo com M4. Sem chave e
            # melhor do que uma variante inventada entrando na base de
            # referencia (mesma regua do ADR 0018).
            eff["family"] = None
            ev["family"] = "none"

    # Familia "pro" sem eco vira "air" (piso de preco do M-series)
    fam = (data.get("family") or "").strip().lower()
    if fam in ("air", "pro") and not re.search(rf"\b{fam}\b", strong + " " + weak):
        eff["family"] = "air"
        ev["family"] = "none"

    # Aqui a OLX corroborava o ANO (critico para Intel). O ramo inteiro morreu
    # com o corte: o ano do Apple Silicon e deterministico pelo chip, e ano
    # Intel so sobrevive como evidencia de refutacao (_INTEL_YEAR_RX acima).

    # A polegada que o vendedor escreveu vence a da IA: ela leu "14 pulgadas"
    # como 13 e jogou um M1 Pro 14" na base do 13".
    pol_texto = polegada_do_texto(strong)
    if pol_texto:
        eff["screen_inches"] = pol_texto
    # MacBook Pro com M1 ou M2 COMUM so existiu em 13". "MacBook Pro 14 M1
    # 16GB" e um M1 Pro com o sufixo esquecido (ou degradado pela
    # corroboracao): o chip mais barato que tem 14" ou 16" e o Pro. Sem isto o
    # anuncio caia na mediana do Pro 13" (metade do preco) e a busca do M1
    # Pro nunca o via.
    if (pol_texto in (14, 16)
            and (eff.get("family") or "").strip().lower() == "pro"
            and eff.get("chip") in ("m1", "m2")):
        ev["chip_pela_tela"] = eff["chip"]
        eff["chip"] = f"{eff['chip']}_pro"
    # O inverso: "MacBook Pro 13 Pulgadas" com chip M1 Pro. O M1 Pro (e todo
    # chip Pro/Max) so existiu em 14" e 16"; quem escreveu 13 tem um Pro com
    # M1 ou M2 comum e chamou de "M1 Pro" o nome da maquina ("Macbook M1 pro").
    # Antes a tela e que perdia (`build_variant_key` forcava 14") e o aviso
    # dizia 14" de um 13", contra a mediana do M1 Pro, que e outro produto.
    # Se nem o chip base teve 13" (M3 em diante), o texto se contradiz: sem
    # chip, sem chave.
    chip_ef = eff.get("chip") or ""
    if (pol_texto == 13
            and (eff.get("family") or "").strip().lower() == "pro"
            and chip_ef.endswith(("_pro", "_max"))):
        base = chip_ef.split("_")[0]
        ev["chip_pela_tela"] = chip_ef
        if 13 in (polegadas_validas("pro", base) or ()):
            eff["chip"] = base
        else:
            ev["chip_refutado"] = chip_ef
            eff["chip"] = None
            ev["chip"] = "none"

    for field, is_ssd in (("ram_gb", False), ("ssd_gb", True)):
        if data.get(field) is None:
            continue
        canon = _num_evidence(data.get(field), strong, weak, is_ssd)
        if canon is not None:
            ram_ok, ssd_ok = config_valida(
                eff.get("chip"),
                canon if field == "ram_gb" else None,
                canon if field == "ssd_gb" else None,
            )
            if not (ram_ok and ssd_ok):
                # Valor que aquele chip nunca teve de fabrica. Tratado como
                # valor NAO PROVADO: cai para a config base, igual a qualquer
                # spec sem eco. Nao se arredonda para a opcao mais proxima,
                # porque isso inventaria um dado que ninguem afirmou.
                ev[f"{field}_impossivel"] = canon
                canon = None
        if canon is None:
            eff[field] = None  # build_keys assume a config base e marca "assumed"
            ev[field] = "none"
        else:
            eff[field] = canon  # valor canonico (1000 -> 1024)

    # Chip que nunca existiu naquela familia (MacBook Air com M1 Max, Neo com
    # M4). Sem chave, em vez de fabricar uma variante que nao e produto nenhum.
    if not familia_valida(eff.get("chip"), (eff.get("family") or "").strip().lower()):
        eff["family"] = None
        ev["family"] = "none"

    # Config impossivel somada a chip que SO o campo estruturado alega: ai o
    # suspeito e o chip, nao a memoria (os 16 Air Intel do ADR 0022).
    if ev.get("chip") == "props" and any(k.endswith("_impossivel") for k in ev):
        eff["chip"] = None
        ev["chip"] = "none"

    return eff, ev


def _unknown_spec(data: dict) -> str | None:
    """O que impediu a chave: familia ou chip fora do catalogo.

    Recebe o payload EFETIVO (pos-corroboracao), que e o contrato do hook em
    base.py e vale para todos os perfis.

    O chip vem do campo PARALELO `chip_desconhecido`, que `_corroborate`
    preenche. Antes dele isto lia o `chip` cru, e tinha de ler: no efetivo, o
    chip nao corroborado ja virou None, e ai nao da para distinguir "chip que
    ninguem confirmou" (normal, silencio) de "chip que o catalogo nao conhece"
    (o caso do ADR 0018). O campo paralelo devolve essa diferenca sem devolver
    junto o risco de uma chave nascer de um chip inventado.

    A FAMILIA continua sendo lida direto: `_corroborate` nao apaga familia fora
    do catalogo (ela nao passa pelos guardas de `familia_valida`, que so falam
    das combinacoes conhecidas), entao o dado ainda esta la no efetivo.

    "intel" sai CALADO: normalize_chip o reconhece, entao ele nao cai aqui.
    Fora do corte e decisao, nao catalogo incompleto (como o iPhone 12).
    """
    fam = (data.get("family") or "").strip().lower()
    if fam and fam != "unknown" and fam not in FAMILIES:
        return f"familia {fam}"
    desconhecido = (data.get("chip_desconhecido") or "").strip().lower()
    if desconhecido:
        return f"chip {desconhecido}"
    # O mesmo aviso para quem chamar com o payload BRUTO (perfil sem
    # corroboracao, teste, chamada direta). Sob o contrato este ramo e INERTE,
    # e nao "por enquanto": o efetivo so carrega em `chip` o que
    # `normalize_chip` aceita ou None, e ha teste que prova isso
    # (`test_o_chip_do_efetivo_e_sempre_canonico_ou_nulo`). Ou seja, ele nunca
    # duplica o aviso de cima nem dispara em falso.
    chip = (data.get("chip") or "").strip().lower()
    if chip and chip != "unknown" and normalize_chip(chip) is None:
        return f"chip {chip}"
    return None


# A negacao aceita as DUAS linguas: o prompt e escrito em pt-BR e a IA pode
# responder nele, mas o anuncio e espanhol e "no existe" tambem aparece. O
# n[ãa]?o cobre "no", "nao" e "não" de uma vez.
_NEGACAO_RX = re.compile(
    r"n[ãa]?o\s+existe|inexistente|n[ãa]?o\s+(?:foi\s+|fue\s+)?lan[çcz]ad"
)
# Distancia maxima, em caracteres, entre o chip e a negacao para que a negacao
# seja SOBRE ele. Sem isto, "el modelo a534 no existe, chip m1 solo en el
# campo estructurado" (recusa correta) seria lida como negacao do M1.
_PERTO = 40

# Mencao de chip na queixa da IA: "m5", "m5 max", "m5-pro", "a18 pro". O
# sufixo e guloso de proposito ("m5 max" antes de "m5", senao a retentativa
# perderia o motivo). Quem julga se a mencao e chip de verdade e
# normalize_chip, que tambem aceita o futuro (m6+).
_CHIP_MENCAO_RX = re.compile(
    r"\ba18(?:[\s\-]*pro)?\b|\bm[1-9]\d?(?:[\s\-]*(?:pro|max))?\b"
)


def _denied_spec(data: dict) -> str | None:
    """O chip que o catalogo afirma e que a IA recusou alegando nao existir.

    Isto nao e julgamento, e CONTRADICAO: o catalogo e a fonte da verdade
    sobre o que a Apple vende, e a IA de lote foi treinada antes do M4 (ADR
    0019 da OLX: "Chip M5 nao existe no mercado atual", 170 recusas).

    Chip futuro (m6+) tambem e protegido: o catalogo o trata como real por
    regra, entao nega-lo e a mesma contradicao (postura do perfil iPhone).
    "intel" e lixo nao disparam: recusa-los pode estar certa, e proteger isso
    transformaria a trava em defensora de clone.

    Cada `inconsistencies` e avaliada SEPARADAMENTE e com proximidade: juntar
    tudo numa string so misturava duas queixas distintas do mesmo anuncio e
    inventava contradicao onde a IA tinha acertado.
    """
    if data.get("is_target"):
        return None
    for item in data.get("inconsistencies") or []:
        texto = str(item).lower()
        neg = _NEGACAO_RX.search(texto)
        if not neg:
            continue
        for m in _CHIP_MENCAO_RX.finditer(texto):
            chip = normalize_chip(m.group(0))
            if chip in (None, "intel"):
                continue
            if min(abs(m.start() - neg.end()), abs(neg.start() - m.end())) <= _PERTO:
                return chip
    return None


# --- Defeito grave e penalidade (espanhol) -----------------------------------
# Tela trincada CONDENA um MacBook (troca cara), ao contrario do iPhone: a
# regua e por perfil de proposito (a licao registrada em base.py da OLX). Roda
# sobre a lista `defects` do LLM, nao sobre a descricao inteira.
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
    """Bateria muito rodada: -8 acima de 800 ciclos (numero da OLX, que nao
    mudou). Campo exclusivo do MacBook, por isso mora no perfil e nao no score
    generico."""
    cycles = ext.get("battery_cycles")
    return -8.0 if isinstance(cycles, int) and cycles > 800 else 0.0


# --- Escopo comercial pelo titulo (espanhol) ---------------------------------
# Mac Intel explicito no titulo (i5/i7, "core", anos 2006-2019) e o MacBook
# branco de policarbonato: nem valem a requisicao de detalhe. O "blanco" so
# conta quando nenhum M-series aparece depois dele; "MacBook Air M1 blanco"
# segue o caminho normal, porque ai o branco e cor, nao o modelo.
#
# 2020 esta FORA desta lista, e foi um achado da revisao da fase 1 (T1.22): e o
# ano-vala. O Air M1 e de novembro de 2020 e e o Apple Silicon mais negociado do
# Wallapop, e muito vendedor nao escreve "M1" no titulo. "MacBook Air 2020"
# nascia `skipped`, sem detalhe e sem IA, ou seja, silencio permanente sobre o
# modelo mais comum do escopo. O Air/Pro Intel de 2020 titulado so com o ano
# passa a gastar uma requisicao de detalhe e morre depois no ramo intel da
# corroboracao (sem chip corroborado nao ha chave, e sem chave nao ha alerta):
# e o trade que este arquivo faz em todo lugar, porque uma requisicao custa
# orcamento e um negocio perdido custa o negocio. O ano continua em
# `_INTEL_YEAR_RX`, onde ele e evidencia de refutacao com as guardas do
# M-series ao redor.
_TITULO_FORA_RX = re.compile(
    r"\bintel\b|\bcore\s*i[3579]\b|\bi[3579]\b"
    r"|\b(200[6-9]|201[0-9])\b"
    r"|\bwhite\b|\bblanco\b(?!.*\bm[1-9])"
)
# Modelo DENTRO do escopo nomeado no titulo: se aparecer, o anuncio segue o
# caminho normal mesmo que tambem cite um sinal antigo. Mesma postura
# conservadora do perfil iPhone: uma requisicao custa orcamento, um negocio
# perdido custa o negocio.
_TITULO_DENTRO_RX = re.compile(r"\bm[1-9]\d?\b|\bneo\b|\b(202[1-9])\b")


# Palavra do produto no titulo (sem acento, minusculo), com os erros comuns
# medidos em producao ("mackbook", "macboock", "mcbook"). Ver
# `palavra_do_produto` em base.py.
_PALAVRA_RX = re.compile(
    r"ma[ck]+\s*-?\s*bo+c?k|mcbook|macbok|\bmbp\b|\bmba\b"
)


def _out_of_scope(titulo: str | None) -> bool:
    """O titulo nomeia SO MacBook fora do escopo? Entao nem vale a requisicao.

    Olha so o TITULO, como no perfil iPhone e pelo mesmo motivo: campo
    estruturado ja mentiu chip (ADR 0022 da OLX), e descartar por causa dele
    perderia oportunidade sem ninguem nunca saber.
    """
    t = (titulo or "").lower()
    return bool(_TITULO_FORA_RX.search(t)) and not _TITULO_DENTRO_RX.search(t)


PROFILE = ProductProfile(
    key="macbook",
    display_name="MacBook",
    display_name_plural="MacBooks",
    noun="MacBook",
    prompt_rules=_PROMPT_RULES,
    extra_fields=_EXTRA_FIELDS,
    build_keys=_build_keys,
    label=variant_label,
    is_ambiguous=is_ambiguous,
    corroborate=_corroborate,
    # Sem isto um chip novo sumiria calado (ADR 0018). O que mantem a aposta de
    # pe sob o contrato do payload efetivo e o campo paralelo
    # `chip_desconhecido`, escrito por `_corroborate`: ele carrega a string do
    # chip que o catalogo nao conhece ate o painel, sem que chave nenhuma possa
    # nascer dela.
    unknown_spec=_unknown_spec,
    denied_spec=_denied_spec,    # sem isto a recusa em bloco mata o lote (ADR 0019)
    grave_defect_rx=_GRAVE_RX,
    score_penalty=_score_penalty,
    out_of_scope=_out_of_scope,
    palavra_do_produto=_PALAVRA_RX,
    spec_props=("brand", "model", "storage_capacity", "condition"),
    # Decisao 3 da spec: nenhum MacBook Apple Silicon real custa menos de 150
    # EUR; abaixo disso e preco simbolico (o "escribeme").
    ref_price_floor_eur=150,
    example_url="https://es.wallapop.com/search?keywords=macbook&min_sale_price=300",
)

register(PROFILE)
