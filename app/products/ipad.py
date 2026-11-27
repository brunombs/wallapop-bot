"""Perfil de produto: iPad (Wallapop, corte por LINHA na seção 2 da spec).

Não veio da OLX: lá não existe perfil de iPad. O que veio de lá, pelo caminho
dos perfis iPhone e MacBook deste repositório, é o MECANISMO, e cada uma das
quatro linhas do iPad pediu emprestado o molde de um deles:

- base e mini cortam por NÚMERO de geração, como o iPhone (base >= 10, mini >= 7);
- Pro corta por CHIP, como o MacBook (M1 em diante; a era A-series fica fora
  por consequência, porque um "A12X" não é um chip M e nunca vira chave);
- Air é o híbrido: corta por geração (>= 5) mas aceita o chip como ALIAS, porque
  o vendedor espanhol escreve "iPad Air M2" com a mesma frequência com que
  escreve "iPad Air 6", e as duas grafias precisam cair na MESMA chave (duas
  chaves para o mesmo produto é a fragmentação que deixa as duas mudas).

Do iPhone também vêm o catálogo aberto para o futuro (geração ou chip acima do
conhecido é REAL e herda a base da linha), o silêncio deliberado do modelo
antigo (`_unknown_spec`) e a corroboração por eco. Do MacBook vem a leitura do
chip como identidade da geração.

A chave de variante é {linha}_{geração ou chip}_{capacidade}_{wifi|cell}, ex:
`ipad_air_6_256_wifi`.

RISCO ACEITO, registrado por decisão do planejamento: o TAMANHO DE TELA fica
FORA da chave. Air e Pro de 13" custam bem mais que os de 11", e a mediana da
variante mistura os dois, o que enviesa o desconto nas duas direções (o 13"
parece barato, o 11" parece caro). Entra no schema como `screen_inches` e é
extraído, mas só será promovido a componente da chave quando houver dado do
próprio acervo para medir a diferença: partir a variante agora dividiria por
dois a amostra de todas elas, e variante sem amostra fica muda para sempre.

O catálogo, os cortes, as regexes e os pesos abaixo vêm do brief da tarefa
(T1.9) e estão preservados como foram escritos, porque eles são a fonte.
"""
from __future__ import annotations

import re
import unicodedata

from app.products import senales_es
from app.products.base import ProductProfile, register

# --- Catálogo ---------------------------------------------------------------
# Modelo canônico -> (ano, capacidade base GB). Derivado + tabelado: base e mini
# por número de geração, air por geração COM aliases de chip, pro por chip.
#
# A tabela existe (e a do iPhone não) porque aqui a base de capacidade NÃO é
# derivável de uma regra: o iPad 10 começa em 64 GB, o 11 em 128, o Pro M4 em
# 256. O que continua sendo REGRA é o futuro (ver `_ano_e_base`).
_MODELOS: dict[str, tuple[int, int]] = {
    "ipad_10": (2022, 64),
    "ipad_11": (2025, 128),
    "ipad_air_5": (2022, 64),      # M1
    "ipad_air_6": (2024, 128),     # M2
    "ipad_air_7": (2025, 128),     # M3
    "ipad_pro_m1": (2021, 128),
    "ipad_pro_m2": (2022, 128),
    "ipad_pro_m4": (2024, 256),
    "ipad_pro_m5": (2025, 256),
    "ipad_mini_7": (2024, 128),
}
# Cortes mínimos por linha (geração futura é aceita por regra acima deles).
_MINIMOS = {"ipad": 10, "ipad_air": 5, "ipad_mini": 7}
# O Pro corta por chip: pro_m{n} com n >= 1. O M3 nunca existiu em iPad Pro,
# mas recusá-lo seria apostar contra a Apple: aceita.
_PRO_CHIPS_MIN = 1
_AIR_CHIP_ALIAS = {"m1": 5, "m2": 6, "m3": 7}   # "iPad Air M2" -> ipad_air_6
# O Pro sem chip dito, mas com ano: "iPad Pro 2021" é o M1. Só vale quando o
# chip NÃO vem no texto (o chip é o dado forte); ano fora desta tabela é iPad
# Pro da era A-series, que está fora do escopo.
_ANO_PARA_CHIP_PRO = {2021: "m1", 2022: "m2", 2024: "m4", 2025: "m5"}
_STORAGES = (64, 128, 256, 512, 1024, 2048)
# Geração acima da conhecida herda este ano e a base do último modelo conhecido
# da linha.
_ANO_FUTURO = 2026

# A numeração do Air anda junto com a do chip desde 2022 (M1 = Air 5), então o
# Air de um chip futuro é derivado em vez de tabelado: "iPad Air M4" é o Air 8
# no dia em que a Apple o lançar, e ninguém precisa abrir este arquivo.
_AIR_CHIP_OFFSET = min(_AIR_CHIP_ALIAS.values()) - min(
    int(c[1:]) for c in _AIR_CHIP_ALIAS
)

# Ordinais que o anúncio espanhol usa por extenso ("décima generación"). Os
# acentos já caíram em `_texto`, então a chave é a forma sem acento.
_ORDINAIS = {
    "primera": 1, "segunda": 2, "tercera": 3, "cuarta": 4, "quinta": 5,
    "sexta": 6, "septima": 7, "octava": 8, "novena": 9, "decima": 10,
    "undecima": 11, "decimoprimera": 11, "duodecima": 12, "decimosegunda": 12,
}

# Linha da vez, na ordem em que precisa ser testada: "mini" antes de "pro"
# porque o iPad mini 7 tem chip A17 **Pro**, e ler aquele "pro" como linha
# mandaria o mini inteiro para a mediana do iPad Pro, que é outro produto e
# outro preço.
_LINHAS = (("mini", "ipad_mini"), ("air", "ipad_air"), ("pro", "ipad_pro"))

_CHIP_RX = re.compile(r"\bm([1-9]\d?)\b")
_ANO_RX = re.compile(r"\b(20\d{2})\b")
# Geração: número de até dois dígitos, com o "a" do ordinal abreviado ("10a").
# Chips ("m4") e anos ("2021") não casam porque falta a fronteira de palavra.
_GERACAO_RX = re.compile(r"\b(\d{1,2})\s*a?\b")
# Ruído que carrega número e envenenaria a leitura da geração: polegadas (o
# "iPad Air 11 pulgadas" é um Air 6 ou 7, nunca um Air 11) e capacidade.
_RUIDO_NUMERICO_RX = re.compile(
    r"\b\d{1,2}(?:\s+\d)?\s*(?:pulgadas?|pulg|inch(?:es)?)\b"
    r"|\b\d{2,4}\s*gb\b|\b\d\s*tb\b"
)


def _texto(valor: str | None) -> str:
    """Grafia de anúncio -> texto comparável: sem acento, sem pontuação.

    Os anúncios são espanhóis e vêm com "10ª generación", "12.9 pulgadas" e
    underscores da própria IA. Uma única normalização serve o parser do modelo
    E a corroboração, e é por isso que "iPad Air 6ª" ecoa o `ipad_air_6`.
    """
    if not valor:
        return ""
    s = unicodedata.normalize("NFKD", str(valor).strip().lower())
    s = "".join(c for c in s if not unicodedata.combining(c))
    s = re.sub(r"[^a-z0-9]+", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def _limpar(t: str) -> str:
    """Tira o ruído numérico e escreve os ordinais por extenso como número."""
    t = _RUIDO_NUMERICO_RX.sub(" ", t)
    for palavra in sorted(_ORDINAIS, key=len, reverse=True):
        t = re.sub(rf"\b{palavra}\b", str(_ORDINAIS[palavra]), t)
    return t


def _parse_modelo(model: str | None) -> tuple[str, int | str | None] | None:
    """Grafia livre -> (linha, geração ou chip), sem julgar escopo.

    Devolve TAMBÉM o que está abaixo do corte e a linha sem geração nenhuma
    (com valor None), porque quem precisa distinguir "iPad antigo" (silêncio) de
    "não é iPad" (aviso de catálogo incompleto) é `_unknown_spec`. Este parse só
    lê; quem decide escopo é `_normalize_model`.

    None = não é iPad nenhum.
    """
    t = _limpar(_texto(model))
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
        # Por CHIP, no molde do MacBook. O ano só entra quando o chip não veio:
        # "iPad Pro M4 2022" é erro de vendedor, e o chip é o dado forte.
        if chip:
            return linha, f"m{int(chip.group(1))}"
        if ano:
            return linha, _ANO_PARA_CHIP_PRO.get(int(ano.group(1)))
        return linha, None
    if linha == "ipad_air" and chip:
        # O alias do chip vem ANTES do número, porque o número solto de um
        # anúncio de Air costuma ser a polegada ("Air 11 pulgadas M2").
        n = int(chip.group(1))
        return linha, _AIR_CHIP_ALIAS.get(f"m{n}", n + _AIR_CHIP_OFFSET)
    if geracao:
        return linha, int(geracao.group(1))
    return linha, None


def _normalize_model(model: str | None) -> str | None:
    """Grafia de anúncio -> chave canônica, ou None se estiver fora do escopo.

    Devolver None para o iPad Air 4 é DELIBERADO e não é a mesma coisa que
    devolver None para "galaxy tab s9": quem separa os dois casos é
    `_unknown_spec`, para que o modelo antigo saia calado e o desconhecido
    apareça no painel (ADR 0018 da OLX).
    """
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
    """O número que ordena a linha: a geração, ou o número do chip no Pro."""
    sufixo = model_key[len(_linha_de(model_key)) + 1 :]
    if sufixo.startswith("m"):
        sufixo = sufixo[1:]
    return int(sufixo) if sufixo.isdigit() else None


def _ano_e_base(model_key: str) -> tuple[int, int] | None:
    """(ano de lançamento, capacidade base) do modelo canônico.

    Modelo FUTURO (aceito por regra) não está na tabela: herda `_ANO_FUTURO` e a
    base do maior modelo conhecido da MESMA linha. Se a Apple subir a base numa
    geração nova, a correção é UMA linha em `_MODELOS`.

    Comparar por número, e não pela ordem alfabética da chave, não é preciosismo:
    "ipad_pro_m10" < "ipad_pro_m5" como texto, e o dia em que isso acontecesse a
    base viria do modelo errado sem nada acusar.
    """
    if model_key in _MODELOS:
        return _MODELOS[model_key]
    linha = _linha_de(model_key)
    n = _ordem(model_key)
    if n is None or n < _MINIMOS.get(linha, _PRO_CHIPS_MIN):
        return None  # abaixo do corte não tem base
    conhecidos = [k for k in _MODELOS if _linha_de(k) == linha]
    if not conhecidos:
        return None
    ultimo = max(conhecidos, key=lambda k: _ordem(k) or 0)
    return _ANO_FUTURO, _MODELOS[ultimo][1]


def _base_storage(model_key: str) -> int | None:
    """Capacidade que a Apple vende de fábrica na configuração mais barata.

    Assumir a BASE quando o anúncio não informa é a mesma régua da corroboração
    textual: a config mais barata é o pior caso, e preço bom no pior caso é
    preço bom de verdade.
    """
    par = _ano_e_base(model_key)
    return par[1] if par else None


def _to_int(v):
    if v is None or isinstance(v, bool):
        return None
    try:
        return int(float(v))
    except (ValueError, TypeError, OverflowError):
        return None


def _snap_storage(gb: int | None) -> int | None:
    if not gb:
        return None
    return min(_STORAGES, key=lambda s: abs(s - gb))


def _unknown_spec(data: dict) -> str | None:
    """O modelo que o catálogo não reconheceu, e SÓ ele.

    Três destinos para um modelo que não vira chave, e a diferença entre eles é
    o que o painel mostra:

    - iPad abaixo do corte (9, Air 4, mini 6, Pro de 2018): silêncio deliberado;
    - iPad acima do conhecido: tratado como real, vira chave, nada a avisar;
    - qualquer outra coisa: aqui, que é o caso do ADR 0018.

    A LINHA SEM GERAÇÃO ("iPad", "iPad Air" secos) também sai calada: o prompt
    manda omitir o campo quando o anúncio não diz a geração, e falta de dado não
    é catálogo incompleto. Avisar ali afogaria o aviso que interessa, porque
    metade dos títulos do Wallapop é só "iPad".
    """
    bruto = (data.get("model") or "").strip()
    if not bruto:
        return None
    if _normalize_model(bruto) is not None:
        return None
    if _parse_modelo(bruto) is not None:
        return None
    return f"modelo {bruto}"


def _build_keys(data: dict):
    """data extraída -> (variant_key, fallback_key, specs assumidas).

    A chave da seção 8: linha + geração/chip + capacidade + celular sim/não.
    """
    model = _normalize_model(data.get("model"))
    if model is None:
        return None, None, []
    assumed: list[str] = []
    storage = _snap_storage(_to_int(data.get("storage_gb")))
    base = _base_storage(model)
    # PISO por modelo, a lição do `iphone_17_128` fantasma: capacidade abaixo da
    # base não é configuração rara, é dado errado, e o estrago não é no anúncio,
    # é na RÉGUA (a chave inexistente vira uma variante própria e passa a ser o
    # preço de referência de si mesma). Só o lado de BAIXO é decidível sem
    # tabela nova: acima da base pode ser configuração que o catálogo ainda não
    # conhece, e chutar ali seria inventar.
    if storage is None or (base and storage < base):
        storage, assumed = base, ["capacidade"]
    # WiFi é a configuração mais barata: assumi-la é o pior caso para quem
    # compra, e preço bom no pior caso é preço bom de verdade. `cellular=False`
    # não é suposição, é o vendedor dizendo que não tem.
    cell = "cell" if data.get("cellular") else "wifi"
    if data.get("cellular") is None:
        assumed = assumed + ["conectividade"]
    return f"{model}_{storage}_{cell}", model, assumed


def _chip_do_air(geracao: int) -> str | None:
    """Air 6 -> "M2". Serve ao rótulo e ao eco da corroboração."""
    for chip, gen in _AIR_CHIP_ALIAS.items():
        if gen == geracao:
            return chip.upper()
    n = geracao - _AIR_CHIP_OFFSET
    return f"M{n}" if n >= 1 else None


def _nome(model_key: str, com_parenteses: bool = False) -> str:
    """Modelo canônico -> nome humano.

    Duas formas, e a diferença é onde o parêntese é gasto: no RÓTULO ele guarda
    o chip do Air ("iPad Air 6 (M2)", que é como o vendedor reconhece o
    aparelho), e na frase do prompt ele guarda o ANO, então lá o chip vai solto
    ("iPad Air 6 M2 (2024)").
    """
    linha = _linha_de(model_key)
    sufixo = model_key[len(linha) + 1 :]
    if linha == "ipad_pro":
        return f"iPad Pro {sufixo.upper()}"
    if linha == "ipad_mini":
        return f"iPad mini {sufixo}"   # a Apple escreve "mini" em minúscula
    if linha == "ipad_air":
        chip = _chip_do_air(int(sufixo))
        if not chip:
            return f"iPad Air {sufixo}"
        if com_parenteses:
            return f"iPad Air {sufixo} ({chip})"
        return f"iPad Air {sufixo} {chip}"
    return f"iPad {sufixo}"


def _label(variant_key: str | None) -> str:
    """Rótulo humano da variante para as notificações."""
    if not variant_key:
        return "iPad nao identificado"
    parts = variant_key.split("_")
    cell = ""
    if parts[-1] in ("wifi", "cell"):
        cell = " WiFi" if parts[-1] == "wifi" else " Cellular"
        parts = parts[:-1]
    # O último trecho só é capacidade se for um valor real de armazenamento,
    # senão é o número do modelo (a `fallback_key` "ipad_10" termina em 10, que
    # é o modelo, não 10GB).
    storage = None
    if len(parts) > 1 and parts[-1].isdigit() and int(parts[-1]) in _STORAGES:
        storage = int(parts[-1])
        parts = parts[:-1]
    nome = _nome("_".join(parts), com_parenteses=True)
    if storage:
        nome += f" {storage}GB"
    return nome + cell


def _frase_modelos_reais(modelos=None) -> str:
    """Lista os modelos com o ano, para o prompt AFIRMAR que existem.

    Derivada, não escrita à mão: o modelo que entrar em `_MODELOS` passa a ser
    afirmado sozinho. Prosa modelo a modelo só protege o modelo que alguém
    lembrou de citar (a lição do Neo, ADR 0018 da OLX).
    """
    modelos = _MODELOS if modelos is None else modelos
    itens = [(_nome(chave), ano) for chave, (ano, _base) in modelos.items()]
    itens.sort(key=lambda item: (item[1], item[0]))
    return ", ".join(f"{nome} ({ano})" for nome, ano in itens)


# A IA de lote foi treinada antes dos modelos mais novos e recusa em BLOCO: no
# MacBook da OLX isso custou 388 anúncios e 24 lotes com 80-100% de recusa (ADR
# 0019). Listar o modelo no campo `model` não basta: o prompt AFIRMA que ele
# existe.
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
teclado prometido no titulo mas ausente.
- `positives`: factura, garantia, caja, precintado, pencil/teclado incluidos.
- Registre em `inconsistencies` divergencias entre titulo, descricao e campos."""

_EXTRA_FIELDS = {
    "model": {"type": "string"},
    "storage_gb": {"type": "integer"},
    "cellular": {"type": "boolean"},
    # Extraído mas FORA da chave, por decisão do planejamento (ver o risco
    # aceito no topo do módulo).
    "screen_inches": {"type": "number"},
}


# --- Corroboração textual (ADR 0008 da OLX) ----------------------------------
# A régua: a chave de variante (que decide COM QUEM o preço é comparado) só usa
# spec com evidência. O modelo exige a palavra do vendedor; o que não se prova
# cai para a base (a configuração mais barata).
#
# Diferença de plataforma: o formulário do Wallapop oferece valores EXATOS
# (`storage_capacity: "256gb"`), não faixas de filtro como a OLX. O
# `_sem_faixas` daquele perfil NÃO é portado, porque não há rótulo de faixa a
# apagar; o eco continua obrigatório porque o campo é auto-preenchível e mente
# (ADR 0022).

# O eco do celular. Curto de propósito: é o vocabulário inteiro com que um
# anúncio espanhol diz que o aparelho tem rede móvel.
_CELULAR_RX = re.compile(r"\b(?:celular|cellular|5g|lte|sim)\b")

# A NEGAÇÃO do celular, e ela não podia ser a guarda genérica da tabela
# espanhola. Aquela janela é de 25 caracteres porque foi calibrada para defeito
# colado na negação ("sin true tone", "nunca cambiada"); a negação do celular é
# uma frase LONGA e substantiva, e "no tiene ranura para tarjeta sim" põe 29
# caracteres entre o "no" e o "sim", ou seja, escapa da janela e o "sim" de um
# iPad WiFi acabaria confirmando celular.
#
# Por isso a negação aqui é ATADA à frase, e não a uma distância: até seis
# palavras entre a negativa e o termo de rede móvel. O limite é generoso de
# propósito, porque os dois erros não custam o mesmo. Deixar passar a negação
# mede um WiFi contra a mediana do CELULAR, que é mais alta, e transforma preço
# normal em desconto aparente: alerta falso, o erro caro. Negar demais só faz o
# aparelho ser comparado com a variante mais barata, que é o pior caso assumido
# em todo este perfil.
_CELULAR_NEGADO_RX = re.compile(
    r"\b(?:no|sin|ni|tampoco|jam[áa]s)\b(?:\s+\w+){0,6}?\s*"
    r"\b(?:celular|cellular|5g|lte|sim)\b"
)
# "Solo WiFi" e "versión WiFi" são a forma POSITIVA de dizer que não há rede
# móvel: não têm negativa nenhuma para uma guarda achar, e são justamente como
# metade dos anúncios de iPad WiFi se descrevem.
_SO_WIFI_RX = re.compile(
    r"\b(?:solo|solamente|unicamente)\s+(?:es\s+|la\s+|version\s+|modelo\s+)?wifi\b"
    r"|\bversion\s+wifi\b"
)


def _tem_celular(texto: str) -> bool:
    """O anúncio AFIRMA rede móvel, sem se desdizer em seguida."""
    if _SO_WIFI_RX.search(texto) or _CELULAR_NEGADO_RX.search(texto):
        return False
    return bool(_CELULAR_RX.search(texto))


def _eco_rx(model_key: str) -> "re.Pattern[str]":
    """As grafias que PROVAM aquele modelo no texto do vendedor.

    Cada linha aceita o que o vendedor realmente escreve: o Air 6 aceita
    "air 6" e "air m2"; o Pro M4 aceita "pro m4" e o "m4" solto; o iPad 10
    aceita "10", "10a" e "decima". O texto chega normalizado por `_texto`, então
    "6ª" já virou "6a" e "décima" já virou "decima".
    """
    linha = _linha_de(model_key)
    sufixo = model_key[len(linha) + 1 :]
    if linha == "ipad_pro":
        alternativas = [rf"pro[\s\-]*{sufixo}", sufixo]
        # O ANO prova o chip no Pro, e sem isto a tabela `_ANO_PARA_CHIP_PRO`
        # seria letra morta: "iPad Pro 2021" (como meio Wallapop anuncia) vira
        # ipad_pro_m1 na normalizacao e em seguida perderia a chave por falta
        # de eco, ou seja, sairia sem comparavel e sem alerta, calado. O ano de
        # outro modelo nao confirma este (2022 nao ecoa m1), entao o unico
        # ruido possivel e um "2021" que fale de outra coisa num anuncio em que
        # a IA JA leu M1.
        alternativas += [
            str(ano) for ano, chip in _ANO_PARA_CHIP_PRO.items() if chip == sufixo
        ]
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
    # O eco em TB vale para os DOIS degraus que a Apple vende assim (1 TB e
    # 2 TB): ninguém escreve "2048 gb" num anúncio, e sem isto o aparelho mais
    # caro da linha cairia para a capacidade base e viraria referência na
    # mediana do 256.
    #
    # O eco é procurado no valor CRU da IA e no degrau CANÔNICO: o LLM devolve
    # 2000 para "2TB" e 500 para "512GB", e com o número cru a conta do TB daria
    # `2000 // 1024 == 1` (procuraria "1 tb", que não existe no anúncio).
    degraus = {v for v in (gb, _snap_storage(gb)) if v}
    if gb is not None and not any(
        re.search(rf"\b{v}\s*gb?\b", strong + " " + weak)
        or (v in (1024, 2048) and re.search(rf"\b{v // 1024}\s*tb\b", strong))
        for v in degraus
    ):
        eff["storage_gb"] = None  # _build_keys assume a capacidade base
        ev["storage_gb"] = "none"
    # Celular custa mais caro que o WiFi, então ele é o que a IA tem incentivo a
    # inventar e o campo estruturado a errar. Sem a palavra do vendedor o
    # aparelho vira WiFi assumido, que compara contra a mediana mais barata: o
    # pior caso para quem compra.
    # A negacao pesa aqui e nao e detalhe: o anuncio de iPad WiFi diz "sin sim"
    # e "no tiene ranura para tarjeta sim", e ler aquele "sim" como eco mediria
    # o aparelho contra a mediana do celular (ver `_tem_celular`).
    if data.get("cellular") and not _tem_celular(strong + " " + weak):
        eff["cellular"] = None
        ev["cellular"] = "none"
    return eff, ev


# --- Escopo comercial pelo título (espanhol) ---------------------------------
# Modelo fora de escopo nomeado no título: nem vale a requisição do detalhe.
_TITULO_FORA_RX = re.compile(
    r"\bipad\s*(?:[1-9])\b(?!\d)"                  # ipad 1..9
    r"|\bipad\s*(?:2017|2018|2019|2020|2021)\b"
    r"|\bipad\s*air\s*[1-4]\b"
    r"|\bipad\s*mini\s*[1-6]\b"
)
# Modelo DENTRO do escopo nomeado no título. Se aparecer, o anúncio segue o
# caminho normal mesmo que também cite um antigo ("iPad Air 6, cambio por Air 4").
_TITULO_DENTRO_RX = re.compile(
    r"\bipad\s*1[0-9]\b|\bair\s*[5-9]\b|\bair\s*m[1-9]\b"
    r"|\bpro\s*m[1-9]\b|\bmini\s*[7-9]\b|\bm[1-9]\b"
)


# Palavra do produto no titulo (sem acento, minusculo). Ver
# `palavra_do_produto` em base.py.
_PALAVRA_RX = re.compile(r"i\s*-?\s*pad|\bipda\b")


def _out_of_scope(titulo: str | None) -> bool:
    """O título nomeia SÓ modelo antigo? Então nem vale a requisição do detalhe.

    Olha só o TÍTULO, de propósito: os campos estruturados são auto-preenchidos
    e já mentiram chip na OLX (ADR 0022), e pular um anúncio por causa deles
    seria perder uma oportunidade sem nunca saber que ela existiu.

    Conservador: título sem geração, ambíguo, ou que cite os dois, segue o
    caminho normal. Uma requisição custa orçamento; um negócio perdido custa o
    negócio.
    """
    t = (titulo or "").lower()
    return bool(_TITULO_FORA_RX.search(t)) and not _TITULO_DENTRO_RX.search(t)


# --- Recusa contraditória (ADR 0019 da OLX) ----------------------------------
# A negação aceita as DUAS línguas: o prompt é escrito em pt-BR e a IA pode
# responder nele, mas o anúncio é espanhol e "no existe" também aparece. O
# `n[ãa]?o` cobre "no", "nao" e "não" de uma vez.
_NEGACAO_DE_MODELO_RX = re.compile(
    r"n[ãa]?o\s+existe|inexistente|n[ãa]?o\s+(?:foi\s+|fue\s+)?lan[çcz]ad"
)
# Distância máxima, em caracteres, entre o modelo e a negação para que a negação
# seja SOBRE ele: sem isto, "el numero de serie no existe, y el vendedor dice
# que es un ipad pro m5" (recusa correta) seria lida como negação do M5.
_PERTO = 40


def _denied_spec(data: dict) -> str | None:
    """O modelo do catálogo que a IA recusou alegando não existir.

    Isto não é julgamento, é CONTRADIÇÃO: o catálogo é a fonte da verdade sobre
    o que a Apple vende, e a IA de lote foi treinada antes dos modelos novos.

    Só vale para modelo que o catálogo CONHECE (ou aceita por regra, o futuro).
    "Galaxy Tab no es un iPad" está certo, e proteger isso transformaria a trava
    em defensora de clone. Modelo fora de escopo (Air 4) também não é protegido:
    recusá-lo não é contradição, e devolver à fila só queimaria tentativa.
    """
    if data.get("is_target"):
        return None
    modelo = _normalize_model(data.get("model"))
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


# --- Sinais de desvalorização (tabela espanhola compartilhada) ---------------
# O iPad usa a tabela dos perfis Apple SEM duas flags do iPhone:
#
# - `face_id_inoperante`: só o iPad Pro tem Face ID, e uma flag que não se
#   aplica à maioria da linha só produziria desconto por engano;
# - `trasera_rota`: a traseira do iPad é alumínio, ela amassa e não racha, e o
#   trinco sem lado declarado já desce para a tela (o pior caso).
_FLAGS = (
    "icloud_bloqueado",
    # O iPad celular tem IMEI e pode ser bloqueado pela operadora como um
    # iPhone. A flag não pesa (é grave, e grave zera pela condição), mas sem ela
    # o anúncio seria zerado por `_GRAVE_RX` sem nada explicar o motivo no
    # painel.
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

# Pesos em pontos do score (0-100). A INVERSÃO em relação ao iPhone é
# deliberada e é a régua de dinheiro deste perfil: num iPad a tela é cara, então
# a quebrada (-10) dói mais que a trocada (-8). No iPhone é o contrário, porque
# lá a troca é barata e o trincado é justamente o que se compra para revender.
#
# As flags GRAVES não aparecem aqui de propósito: elas zeram pela condição, e
# somar peso seria descontar duas vezes a mesma coisa.
_PESOS: dict[str, int] = {
    "pantalla_rota": -10,
    "pantalla_cambiada": -8,
    "camara_o_audio": -5,
    "bateria_cambiada": -4,
    "precintado_o_garantia": 3,
}


def _score_penalty(ext: dict) -> float:
    """Soma dos sinais. Sem saúde de bateria: ao contrário do iPhone, o anúncio
    de iPad quase nunca a cita, e o campo viraria o `battery_cycles` que base.py
    registra (extraído, gravado e nunca consultado)."""
    return float(sum(_PESOS.get(f, 0) for f in ext.get("flags") or []))


PROFILE = ProductProfile(
    key="ipad",
    display_name="iPad",
    display_name_plural="iPads",
    noun="iPad",
    prompt_rules=_PROMPT_RULES,
    extra_fields=_EXTRA_FIELDS,
    build_keys=_build_keys,
    unknown_spec=_unknown_spec,  # sem isto um modelo novo sumiria calado (ADR 0018)
    denied_spec=_denied_spec,    # sem isto a recusa em bloco mata o lote (ADR 0019)
    grave_defect_rx=_GRAVE_RX,
    text_flags=_text_flags,
    score_penalty=_score_penalty,
    out_of_scope=_out_of_scope,
    palavra_do_produto=_PALAVRA_RX,
    label=_label,
    corroborate=_corroborate,
    spec_props=("brand", "model", "storage_capacity", "condition"),
    # Decisão 3 da spec: o iPad tem piso próprio de 60 EUR. A linha começa mais
    # barata que iPhone e MacBook (um iPad 10 usado sai por pouco mais de 200,
    # e o piso existe contra preço SIMBÓLICO, o "escríbeme", não contra produto
    # barato).
    ref_price_floor_eur=60,
    example_url="https://es.wallapop.com/search?keywords=ipad%20air&min_sale_price=150",
)

register(PROFILE)
