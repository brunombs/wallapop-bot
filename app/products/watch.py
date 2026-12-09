"""Perfil de produto: Apple Watch (Wallapop, corte assimétrico da seção 2).

Não veio da OLX (lá não existe perfil de relógio). O MECANISMO é o dos perfis
Apple deste repositório, e o molde mais próximo é o iPad: catálogo com mais de
uma linha, futuro aceito por regra, corroboração por eco e a conectividade
dentro da chave, com a negação atada à frase.

O que muda, e é a razão de o arquivo existir em vez de uma linha nova no iPad:

- o CORTE é assimétrico. Series 10 em diante (a Apple mudou a caixa em 2024, e
  o que veio antes é outro produto no bolso do comprador), TODO Ultra (inclusive
  o de 2022, que continua caro) e NENHUM SE, que é a linha barata e não é o
  negócio deste bot;
- o Ultra não tem eixo de configuração. A Apple vende UM Ultra por geração
  (49mm, titânio, celular), então a chave dele é a geração e mais nada; partir
  aquela amostra em sufixos que não existem só deixaria a variante muda;
- o Series tem três eixos (caixa, material, conectividade) e os três seguem a
  mesma régua do resto do repositório: sem eco do vendedor, cai para a
  configuração MAIS BARATA (42mm, alumínio, GPS). Se o preço é bom no pior
  caso, é bom de verdade.

A chave de variante é `watch_series_{ger}_{caixa}_{material}_{gps|cell}`
(ex: `watch_series_10_46_aluminio_gps`) ou `watch_ultra_{ger}`; a de fallback é
`watch_series_{ger}` / `watch_ultra_{ger}`.

CONTRATO com quem monta o texto forte (título + descrição) e ainda não existe:
juntar os dois campos com ESPAÇO apaga o limite entre eles, e um título que
termina em "Apple Watch Ultra" seguido de uma descrição que começa em "2
cargadores incluidos" faz este perfil ler um Ultra 2 onde há um Ultra 1. Use
`base.texto_forte`, que junta com pausa de frase. É a mesma razão pela qual a
quebra de linha e o marcador de lista contam como pausa aqui (ver
`_texto_pausado`).

O catálogo, os cortes, as regexes e os pesos abaixo vêm do brief da tarefa
(T1.10) e estão preservados como foram escritos, porque eles são a fonte.
"""
from __future__ import annotations

import re
import unicodedata

from app.products import senales_es
from app.products.base import ProductProfile, register

# --- Catálogo ---------------------------------------------------------------
# (linha, geração) -> (ano, caixas mm, materiais). Tabela, e não regra, porque
# nada aqui é derivável: a caixa mudou de 41/45 para 42/46 no Series 10, e o
# titânio só existe a partir dele (antes era aço). O que continua sendo REGRA é
# o futuro (ver `_config`).
_SERIES: dict[int, tuple[int, tuple[int, ...], tuple[str, ...]]] = {
    10: (2024, (42, 46), ("aluminio", "titanio")),
    11: (2025, (42, 46), ("aluminio", "titanio")),
    # Lancado em 09/2026: 22 anuncios no acervo em 12/2026, 42/46mm aluminio.
    12: (2026, (42, 46), ("aluminio", "titanio")),
}
# Ultra: sempre 49mm titânio cellular, uma configuração por geração.
_ULTRA: dict[int, int] = {1: 2022, 2: 2023, 3: 2025}

_SERIES_MIN = 10                         # Series 9 e anteriores ficam fora
_GERACAO_MAX_CONHECIDA = max(_SERIES)    # Series acima: aceita por regra (anual)
_ULTRA_MAX_CONHECIDO = max(_ULTRA)
_CAIXA_BASE = 42                         # a menor e a mais barata
_MATERIAL_BASE = "aluminio"
# Geração acima da conhecida herda este ano e a configuração da última conhecida.
_ANO_FUTURO = 2027

_PREFIXO = "watch"
_SERIE = "series"
_ULTRA_NOME = "ultra"


def _texto(valor: str | None) -> str:
    """Grafia de anúncio -> texto comparável: sem acento, sem pontuação.

    Os anúncios são espanhóis e vêm com "46 mm.", "titanio natural" e traços
    da própria IA. Uma única normalização serve o parser do modelo E a
    corroboração, e é por isso que "e-SIM" ecoa o celular.
    """
    if not valor:
        return ""
    s = unicodedata.normalize("NFKD", str(valor).strip().lower())
    s = "".join(c for c in s if not unicodedata.combining(c))
    s = re.sub(r"[^a-z0-9]+", " ", s)
    return re.sub(r"\s+", " ", s).strip()


# A pontuação que TERMINA uma ideia. Vira uma barra, que não é espaço e por isso
# nenhum `\s*` atravessa.
#
# Só pontuação de FRASE, e a lista é curta por experiência cara: parêntese,
# colchete, barra e hífen separam DENTRO do nome do modelo ("Ultra (2ª
# generación)", "Ultra-3", "Ultra / 2 / 49mm"), e tratá-los como fim de ideia
# mandava um Ultra 2 ou 3 real para a amostra do `watch_ultra_1`, que é a
# direção cara (o Ultra 1 legítimo passa a parecer caro perto de uma mediana
# contaminada).
#
# A quebra de linha e o marcador de lista entram porque são os dois limites mais
# comuns de um anúncio REAL: metade das descrições do Wallapop é uma lista de
# itens, e "Ultra\n2 cargadores incluidos" não tem pontuação nenhuma.
_PAUSA_RX = re.compile(r"[.,;:!?\n\r•*]+")


def _texto_pausado(valor: str | None) -> str:
    """Como `_texto`, mas a pontuação de frase vira uma PAUSA que não some.

    `_texto` apaga a pontuação, e para o eco do modelo isso é o certo ("Series
    10, 46mm" tem de casar com os dois). Para a geração do Ultra é o contrário,
    porque ali o número SOBREPÕE a alegação da IA: "Apple Watch Ultra, 2 correas
    de regalo" e "Apple Watch Ultra. 8 meses de uso" viravam "ultra 2" e
    "ultra 8", e um número que fala de outra coisa cunhava geração.
    """
    if not valor:
        return ""
    s = unicodedata.normalize("NFKD", str(valor).strip().lower())
    s = "".join(c for c in s if not unicodedata.combining(c))
    s = _PAUSA_RX.sub(" | ", s)
    s = re.sub(r"[^a-z0-9|]+", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def _to_int(v):
    if v is None or isinstance(v, bool):
        return None
    try:
        return int(float(v))
    except (ValueError, TypeError, OverflowError):
        return None


def _linha_de(valor: str | None) -> str | None:
    """O campo `linha` da IA -> "series", "ultra", "se", ou None.

    Aceita a frase inteira ("apple watch series 10") além do valor do enum,
    porque o LLM devolve o enum na maioria das vezes e a frase no resto, e o
    custo de aceitar as duas formas é um `search` em vez de um `==`.

    O "se" é reconhecido justamente para poder sair CALADO: sem ele, todo Apple
    Watch SE viraria "catálogo incompleto" no painel e afogaria o aviso que o
    ADR 0018 criou.
    """
    t = _texto(valor)
    if not t:
        return None
    if re.search(rf"\b{_ULTRA_NOME}\b", t):
        return _ULTRA_NOME
    # Antes do "series" de propósito: "se" e "series" começam igual, e é o `\b`
    # que os separa ("series" não casa `\bse\b`).
    if re.search(r"\bse\b", t):
        return "se"
    if re.search(r"\bseries?\b", t):
        return _SERIE
    return None


def _normalize_model(linha: str | None, geracao=None) -> str | None:
    """(linha, geração) -> chave canônica, ou None se estiver fora do escopo.

    Devolver None para o Series 9 e para o SE é DELIBERADO e não é a mesma coisa
    que devolver None para "galaxy watch": quem separa os dois casos é
    `_unknown_spec`, para que o modelo fora do corte saia calado e a linha
    desconhecida apareça no painel (ADR 0018 da OLX).

    Ultra SEM geração é o Ultra 1, e isso não é suposição: "Apple Watch Ultra"
    é o nome comercial do aparelho de 2022. Series sem geração é dado faltando,
    e vira None (o prompt manda omitir o campo quando o anúncio não diz).
    """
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
    """Chave canônica -> (linha, geração)."""
    _pref, nome, ger = model_key.split("_", 2)
    return nome, int(ger)


def _e_ultra(model_key: str) -> bool:
    return model_key.startswith(f"{_PREFIXO}_{_ULTRA_NOME}_")


def _config(model_key: str) -> tuple[int, tuple[int, ...], tuple[str, ...]]:
    """(ano, caixas, materiais) do modelo canônico.

    Geração FUTURA (aceita por regra) não está na tabela: herda `_ANO_FUTURO` e
    a configuração da maior geração conhecida da MESMA linha. Se a Apple mudar a
    caixa numa geração nova, a correção é UMA linha em `_SERIES`.
    """
    nome, ger = _partes(model_key)
    if nome == _ULTRA_NOME:
        return _ULTRA.get(ger, _ANO_FUTURO), (49,), ("titanio",)
    if ger in _SERIES:
        return _SERIES[ger]
    _ano, caixas, materiais = _SERIES[max(_SERIES)]
    return _ANO_FUTURO, caixas, materiais


def _unknown_spec(data: dict) -> str | None:
    """A linha que o catálogo não reconheceu, e SÓ ela.

    Três destinos para um Apple Watch que não vira chave, e a diferença entre
    eles é o que o painel mostra:

    - SE, Series 9 ou anterior: fora de escopo por decisão, silêncio;
    - Series ou Ultra acima do conhecido: tratado como real, vira chave;
    - qualquer outra linha: aqui, que é o caso do ADR 0018.

    A linha VAZIA ou "unknown" também sai calada: o prompt manda omitir os
    campos quando o anúncio só diz "Apple Watch", e falta de dado não é catálogo
    incompleto. Avisar ali afogaria o aviso que interessa.
    """
    bruto = str(data.get("linha") or "").strip()
    if not bruto or _texto(bruto) == "unknown":
        return None
    if _linha_de(bruto) is not None:
        return None
    return f"linha {bruto}"


def _build_keys(data: dict):
    """data extraída -> (variant_key, fallback_key, specs assumidas).

    A chave da seção 8: linha + geração + caixa + material + GPS/celular.
    """
    model = _normalize_model(data.get("linha"), data.get("geracao"))
    if model is None:
        return None, None, []
    nome, _ger = _partes(model)
    # O Ultra é configuração ÚNICA: a chave é a geração e mais nada. Aceitar os
    # eixos do Series aqui partiria a amostra em variantes que a Apple não
    # vende, e variante sem amostra fica muda para sempre.
    if nome == _ULTRA_NOME:
        return model, model, []

    _ano, caixas, materiais = _config(model)
    assumed: list[str] = []
    # Caixa que aquela geração não vende não é configuração rara, é dado errado
    # (41mm é a caixa do Series 9, que está fora do escopo). E o estrago não é
    # no anúncio, é na RÉGUA: a chave inexistente vira uma variante própria e
    # passa a ser o preço de referência de si mesma (o `iphone_17_128` fantasma
    # medido na OLX em 02/08/2026).
    caixa = _to_int(data.get("caixa_mm"))
    if caixa not in caixas:
        caixa = _CAIXA_BASE if _CAIXA_BASE in caixas else min(caixas)
        assumed.append("caixa")
    material = _texto(data.get("material"))
    if material not in materiais:
        material = _MATERIAL_BASE if _MATERIAL_BASE in materiais else materiais[0]
        assumed.append("material")
    # GPS é a configuração mais barata: assumi-la é o pior caso para quem
    # compra. `cellular=False` não é suposição, é o vendedor dizendo que não tem.
    cell = "cell" if data.get("cellular") else "gps"
    if data.get("cellular") is None:
        assumed.append("conectividade")
    return f"{model}_{caixa}_{material}_{cell}", model, assumed


# Rótulo em pt-BR (é o dono quem lê a notificação), com acento, ao contrário
# das chaves, que são ASCII para nunca dependerem de normalização.
_MATERIAL_HUMANO = {"aluminio": "alumínio", "titanio": "titânio"}
_CONECTIVIDADE_HUMANA = {"gps": "GPS", "cell": "Cellular"}


def _nome(model_key: str) -> str:
    """Modelo canônico -> nome humano. O primeiro Ultra não tem número."""
    nome, ger = _partes(model_key)
    if nome == _ULTRA_NOME:
        return "Apple Watch Ultra" + (f" {ger}" if ger > 1 else "")
    return f"Apple Watch Series {ger}"


# As duas formas de chave que este perfil produz, e SÓ elas. O rótulo é lido a
# partir de chave gravada no banco, que pode ser antiga ou de uma versão
# anterior do catálogo: casar a forma inteira (em vez de fatiar por posição)
# é o que impede uma chave estranha de virar exceção dentro da notificação, que
# é justamente onde o alerta se perderia sem ninguém ver.
_CHAVE_RX = re.compile(
    rf"^{_PREFIXO}_({_SERIE}|{_ULTRA_NOME})_(\d+)(?:_(\d+)_([a-z]+)_(gps|cell))?$"
)


def _label(variant_key: str | None) -> str:
    """Rótulo humano da variante para as notificações.

    Serve a variante e a `fallback_key` ("watch_series_10"), que também aparece
    no painel: ler os eixos sem checar a forma transformaria a fallback num
    rótulo quebrado.
    """
    m = _CHAVE_RX.match(variant_key or "")
    if m is None:
        return "Apple Watch nao identificado"
    linha, ger, caixa, material, conectividade = m.groups()
    nome = _nome(f"{_PREFIXO}_{linha}_{ger}")
    if caixa is None:
        return nome
    return (
        f"{nome} {caixa}mm "
        f"{_MATERIAL_HUMANO.get(material, material)} "
        f"{_CONECTIVIDADE_HUMANA.get(conectividade, conectividade)}"
    )


def _frase_modelos_reais(series=None, ultra=None) -> str:
    """Lista os modelos com o ano, para o prompt AFIRMAR que existem.

    Derivada, não escrita à mão: o modelo que entrar no catálogo passa a ser
    afirmado sozinho. Prosa modelo a modelo só protege o modelo que alguém
    lembrou de citar (a lição do Neo, ADR 0018 da OLX).
    """
    series = _SERIES if series is None else series
    ultra = _ULTRA if ultra is None else ultra
    itens = [(f"Series {ger}", dados[0]) for ger, dados in sorted(series.items())]
    itens += [
        (_nome(f"{_PREFIXO}_{_ULTRA_NOME}_{ger}").removeprefix("Apple Watch "), ano)
        for ger, ano in sorted(ultra.items())
    ]
    return ", ".join(f"{nome} ({ano})" for nome, ano in itens)


# A IA de lote foi treinada antes dos modelos mais novos e recusa em BLOCO: no
# MacBook da OLX isso custou 388 anúncios e 24 lotes com 80-100% de recusa (ADR
# 0019). Listar o modelo no campo `linha` não basta: o prompt AFIRMA que ele
# existe.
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
cargador.
- `positives`: factura, garantia, AppleCare, caja, precintado, correas extras.
- Registre em `inconsistencies` divergencias entre titulo, descricao e campos."""

_EXTRA_FIELDS = {
    "linha": {"type": "string", "enum": ["series", "ultra", "se", "unknown"]},
    "geracao": {"type": "integer"},
    "caixa_mm": {"type": "integer"},
    "material": {"type": "string", "enum": ["aluminio", "titanio", "unknown"]},
    "cellular": {"type": "boolean"},
}


# --- Corroboração textual (ADR 0008 da OLX) ----------------------------------
# A régua: a chave de variante (que decide COM QUEM o preço é comparado) só usa
# spec com evidência. A geração exige a palavra do vendedor; o que não se prova
# cai para a base (a configuração mais barata).
#
# Diferença de plataforma: o formulário do Wallapop oferece valores EXATOS, não
# faixas de filtro como a OLX. O `_sem_faixas` daquele perfil NÃO é portado,
# porque não há rótulo de faixa a apagar; o eco continua obrigatório porque o
# campo é auto-preenchível e mente (ADR 0022).

# O CONTEXTO Apple exigido ao redor de "ultra", pelo mesmo motivo que a forma
# curta da série exige "watch": "Ultra" é nome de modelo de outra marca, e um
# "también vendo un Galaxy S24 Ultra" no mesmo anúncio dirigiria a chave de um
# relógio que não está à venda ali. As três grafias são as que o vendedor usa
# ("Apple Watch Ultra", "Apple Ultra", "AW Ultra").
#
# RESÍDUO REGISTRADO: o "Galaxy Watch Ultra" da Samsung casa "watch ultra" e
# esta guarda não o separa. Quem o barra é o `is_target` do prompt (outros
# smartwatches saem fora), não o eco.
#
# CUSTO ACEITO, do outro lado: a adjacência silencia "reloj ultra 2 49mm" e
# "apple watch, modelo ultra 2". Afrouxá-la para presença-no-anúncio (algumas
# palavras entre a marca e o "ultra") reabriria o caso Samsung e, pior, casaria
# o "ultra" ADVÉRBIO, que em espanhol é comuníssimo ("ultra barato", "ultra
# cuidado"). Silêncio é o lado barato de errar; alerta falso não é.
_CONTEXTO_ULTRA = rf"\b(?:apple|watch|aw)\s*{_ULTRA_NOME}"
# A linha Ultra, sem geração. É evidência da LINHA e é o que permite o Ultra 2
# alegado num anúncio que só escreve "Ultra" cair para o Ultra 1, o mais barato,
# em vez de sair sem chave.
_LINHA_ULTRA_RX = re.compile(_CONTEXTO_ULTRA + r"\b")


def _eco_alternativas(model_key: str) -> list[str]:
    """As grafias que PROVAM aquele modelo no texto do vendedor.

    O Series aceita "series 10"/"serie 10" e a forma curta do título ("watch
    10", "watch s10"); o Ultra aceita "ultra 2", e o Ultra 1 aceita também o
    "ultra" seco, que é como a Apple batizou o aparelho de 2022.

    A forma curta `s{ger}` NÃO vale solta, e isto não é preciosismo: "s10" é
    grafia de OUTRA marca, e um "vendo también un Galaxy S10" no mesmo anúncio
    corroboraria um Series 10 que não está à venda ali, jogando o preço do
    relógio na mediana de uma variante que não é a dele. Exigir o "watch" ao
    lado custa perder o anúncio que escreve só "S10" (que sai calado, o lado
    barato de errar) e mata o falso positivo inteiro.
    """
    nome, ger = _partes(model_key)
    if nome == _ULTRA_NOME:
        # O contexto Apple pelo mesmo motivo do `s{ger}`: "Ultra" é nome de
        # modelo de outra marca ("Galaxy S24 Ultra"), e um deles citado de
        # passagem no anúncio corroboraria o relógio que não está à venda ali.
        alternativas = [rf"{_CONTEXTO_ULTRA}\s*{ger}"]
        if ger == 1:
            alternativas.append(_CONTEXTO_ULTRA)
        return alternativas
    return [rf"series?\s*{ger}", rf"watch\s*s?{ger}"]


def _eco_rx(model_key: str) -> "re.Pattern[str]":
    return re.compile(r"\b(?:" + "|".join(_eco_alternativas(model_key)) + r")\b")


# O que, vindo logo depois de um número, prova que ele NÃO era nem tamanho de
# caixa nem geração: é a unidade que separa um modelo de um preço, de um prazo
# de garantia ou de quantas correas o vendedor está dando de brinde.
#
# `_texto` apaga a pontuação, então "Series 10, 46 euros" e "Ultra, 2 correas"
# chegam aqui como "series 10 46 euros" e "ultra 2 correas": sem esta lista, o
# número da frase seguinte cola no modelo e vira spec.
#
# CUSTO ACEITO e registrado: "46€" perde o símbolo em `_texto` e vira um "46"
# nu, que esta lista não alcança. Sobram os outros dois guardas (a pausa de
# frase, em `_texto_pausado`, e a exclusividade em `_caixa_provada`).
#
# LISTA DO QUE NÃO PODE, e não do que pode, de propósito. A alternativa
# (enumerar o que PODE seguir o numeral: fim de segmento, mm, 49, gen, titanio,
# gps...) parece mais fechada e é PIOR aqui, porque o vendedor escreve prosa
# depois do modelo: "Ultra 2 impecable", "Ultra 2 como nuevo", "Ultra 2 con
# caja". Cada um desses seria recusado por falta de permissão e cairia no
# `watch_ultra_1`, que é exatamente a direção cara que este arquivo passou dois
# rounds fechando. E, depois da pausa de frase, o que sobra para esta lista NÃO
# é só a frase de quantidade sem pontuação nenhuma ("Ultra 2 correas
# incluidas"): desde que o round 3 devolveu hífen, parêntese, colchete, chave,
# barra e mais ao papel de separador de nome de modelo (correto, eles separam
# DENTRO do nome), a posição depois deles também é desta lista. "Ultra - 2
# cargadores" e "Ultra (2 fotos)" chegam aqui com o número colado no modelo, e
# quem os segura é o substantivo de quantidade, não a pausa.
_RUIDO_APOS_NUMERO = (
    r"(?!\s*(?:eur|euros?|pavos|gb|tb|dias?|semanas?|meses?|a[nñ]os?|ciclos?"
    r"|unidades?|piezas?|correas?|pulseras?|cargadores?|fotos?|esferas?|km|cm)\b)"
)

# A geração do Ultra NOMEADA no texto, nas três grafias que o vendedor espanhol
# usa: numeral ("ultra 2", "ultra 2a"), ordinal por extenso ("ultra segunda
# generación") e romano ("Ultra II"), que é como a própria Apple escreve no
# material de marketing.
#
# Este é o caminho que SOBREPÕE a alegação da IA, então tudo aqui é guarda:
#
# - o CONTEXTO Apple é obrigatório, senão o "Galaxy S24 Ultra" do anúncio
#   vizinho vira evidência de um relógio que não está à venda ali;
# - "de segunda mano" é "usado", não a segunda geração, e é das frases mais
#   comuns do Wallapop. Por isso o ordinal EXIGE "generación" logo em seguida;
# - "Ultra 49 mm" é a CAIXA, e "Ultra, 5 meses de garantía" é um prazo. Por isso
#   o numeral aceita um dígito só, leva a lista de unidades de ruído e é lido
#   sobre o texto COM as pausas de frase preservadas.
_ORDINAIS_ULTRA = {
    "primera": 1, "segunda": 2, "tercera": 3, "cuarta": 4, "quinta": 5,
    "sexta": 6, "septima": 7, "octava": 8, "novena": 9,
}
# Do mais longo para o mais curto: a alternância do `re` para no primeiro que
# casar, e "i" antes de "ii" leria "Ultra III" como Ultra 1.
_ROMANOS_ULTRA = {"viii": 8, "vii": 7, "iii": 3, "vi": 6, "iv": 4, "ii": 2, "v": 5, "i": 1}
_ULTRA_GERACAO_RX = re.compile(
    rf"{_CONTEXTO_ULTRA}\s*(?:gen(?:eracion)?\s*)?([1-9])\s*a?\b{_RUIDO_APOS_NUMERO}"
    rf"|{_CONTEXTO_ULTRA}\s*({'|'.join(_ORDINAIS_ULTRA)})\s*gen(?:eracion)?\b"
    rf"|{_CONTEXTO_ULTRA}\s*({'|'.join(_ROMANOS_ULTRA)})\b"
)


def _geracoes_ultra_no_texto(texto: str) -> set[int]:
    """Todas as gerações de Ultra que o texto NOMEIA, e que EXISTEM.

    O teto é o catálogo mais um (a Apple lança um por ano): ruído que escapasse
    dos outros guardas cunharia um `watch_ultra_8` que `_config` aceitaria como
    futuro e `_label` renderizaria com cara de produto, e chave fantasma vira
    preço de referência de si mesma (a lição do `iphone_17_128` da OLX).

    O teto vale só para o que é lido do TEXTO. A geração que a IA alega continua
    passando pelo eco normal sem teto nenhum, que é o que mantém o catálogo
    aberto para o futuro; e o dia em que o Ultra seguinte sair, é uma linha em
    `_ULTRA` que move os dois.
    """
    achadas: set[int] = set()
    for numeral, ordinal, romano in _ULTRA_GERACAO_RX.findall(texto):
        if numeral:
            achadas.add(int(numeral))
        elif ordinal:
            achadas.add(_ORDINAIS_ULTRA[ordinal])
        else:
            achadas.add(_ROMANOS_ULTRA[romano])
    return {g for g in achadas if g <= _ULTRA_MAX_CONHECIDO + 1}


# Todo tamanho de caixa que a Apple já vendeu, e não só os do escopo: quem lê
# esta lista é o guarda de ambiguidade abaixo, e ele precisa RECONHECER o 45mm
# de uma correa antiga para saber que o texto nomeia dois tamanhos.
_CAIXAS_CONHECIDAS = (38, 40, 41, 42, 44, 45, 46, 49)


def _eco_caixa_rx(model_key: str, caixa: int) -> "re.Pattern[str]":
    """O eco de UM tamanho de caixa: "46mm", "46 mm", ou o número COLADO à geração.

    A adjacência não é enfeite: um "46" solto em qualquer lugar do anúncio é
    tão provavelmente um preço ou um envio quanto uma caixa, e ler 46mm onde o
    vendedor tem 42mm compara o aparelho com a mediana MAIS CARA, que é o erro
    que produz alerta falso.

    Esta função só diz se AQUELE tamanho aparece. Quem decide se ele está
    provado é `_caixa_provada`, porque um anúncio pode nomear dois.
    """
    eco = "|".join(_eco_alternativas(model_key))
    return re.compile(
        rf"\b{caixa}\s*mm\b|\b(?:{eco})\s*{caixa}\b{_RUIDO_APOS_NUMERO}"
    )


def _caixa_provada(model_key: str, caixa: int, texto: str) -> bool:
    """O texto nomeia aquele tamanho de caixa, e SÓ ele.

    O "só ele" é o guarda que faltava: a correa é cotada em mm no Wallapop, e
    "Series 10 42mm, incluyo correa de 46 mm" tem os dois números. Ler o da
    correa precificaria um 42mm contra a mediana do 46mm, que é mais alta, e
    essa é a direção do alerta falso.

    Ambíguo é ambíguo nos DOIS sentidos: quando o anúncio nomeia dois tamanhos,
    nem o que a IA alegou escapa, e a chave cai para a caixa base (a mais
    barata). Perde-se a precisão do anúncio que dá o relógio e a correa em
    tamanhos diferentes; ganha-se não medir um aparelho contra a variante
    errada, que é o que custa caro.
    """
    achadas = {c for c in _CAIXAS_CONHECIDAS if _eco_caixa_rx(model_key, c).search(texto)}
    return achadas == {caixa}


# O eco de cada material. O titânio é o que custa mais caro, então é o que a IA
# tem incentivo a inventar; o alumínio também exige eco, não porque mudaria a
# chave (ele É a base), mas porque `assumed` é o que o painel mostra sobre a
# evidência, e dizer "assumido" sobre uma palavra escrita seria mentir.
_ECO_MATERIAL: dict[str, "re.Pattern[str]"] = {
    "aluminio": re.compile(r"\balumini?(?:o|um)\b"),
    "titanio": re.compile(r"\btitani(?:o|um)\b"),
}

# O eco do celular. Curto de propósito: é o vocabulário inteiro com que um
# anúncio espanhol diz que o relógio tem rede móvel. O `e\s*sim` cobre "esim" e
# o "e-SIM" que `_texto` transforma em "e sim".
_CELULAR_RX = re.compile(r"\b(?:celular|cellular|lte|e\s*sim)\b")
# A NEGAÇÃO do celular, ATADA à frase e não a uma distância em caracteres. A
# guarda genérica da tabela espanhola tem janela de 25 caracteres porque foi
# calibrada para defeito colado na negação ("sin true tone"); a negação da rede
# móvel é uma frase longa ("no tiene la version con esim") e escaparia dela.
#
# O limite de seis palavras é generoso de propósito, porque os dois erros não
# custam o mesmo: deixar passar a negação mede um GPS contra a mediana do
# celular, que é mais alta, e transforma preço normal em desconto aparente
# (alerta falso, o erro caro). Negar demais só compara o aparelho com a variante
# mais barata, que é o pior caso assumido em todo este perfil.
_CELULAR_NEGADO_RX = re.compile(
    r"\b(?:no|sin|ni|tampoco|jam[áa]s)\b(?:\s+\w+){0,6}?\s*"
    r"\b(?:celular|cellular|lte|e\s*sim)\b"
)
# "Solo GPS" e "versión GPS" são a forma POSITIVA de dizer que não há rede
# móvel: não têm negativa nenhuma para uma guarda achar, e são justamente como
# metade dos anúncios de Watch GPS se descrevem.
_SO_GPS_RX = re.compile(
    r"\b(?:solo|solamente|unicamente)\s+(?:es\s+|la\s+|version\s+|modelo\s+)?gps\b"
    r"|\bversion\s+gps\b"
)


def _celular_negado(texto: str) -> bool:
    """O anúncio DIZ que não tem rede móvel, das duas formas com que se diz."""
    return bool(_SO_GPS_RX.search(texto) or _CELULAR_NEGADO_RX.search(texto))


def _tem_celular(texto: str) -> bool:
    """O anúncio AFIRMA rede móvel, sem se desdizer em seguida."""
    return not _celular_negado(texto) and bool(_CELULAR_RX.search(texto))


# A geracao do Series ESCRITA pelo vendedor: "series 10", "serie 11", "watch
# s10", "watch 10". Le o texto com as pausas de frase (`_texto_pausado`), para
# o numero da frase seguinte nao colar no modelo, e com a lista de ruido, para
# "apple watch 2 correas" nao virar Series 2. "46mm" nao casa: o `\b` depois do
# numero exige que ele termine ali.
_SERIES_NO_TEXTO_RX = re.compile(
    rf"\b(?:series?|watch\s*s?)\s*(\d{{1,2}})\b(?!\s*mm){_RUIDO_APOS_NUMERO}"
)
_SE_NO_TEXTO_RX = re.compile(r"\bwatch\s*se\b")


# "Apple Watch 46 mm" sem geracao (09/12/2026): a caixa de 46 mm so existe do
# Series 10 em diante (S10, S11 e S12), entao ela e prova de "Series 10 ou mais
# novo". Assume a mais barata, que e a regua do perfil.
_GERACAO_DA_CAIXA_46 = min(g for g, (_ano, caixas, _mat) in _SERIES.items()
                           if 46 in caixas)
_CAIXA_46_RX = re.compile(r"\b46\s*mm\b")
_OUTRA_CAIXA_RX = re.compile(r"\b(?:38|40|41|42|44|45|49)\s*mm\b")
# "correa de 46 mm" fala da pulseira/capa, nao da caixa do relogio.
_PULSEIRA_ANTES_RX = re.compile(r"(?:correa|pulsera|funda|protector|cristal)\b[^|]{0,20}$")


def _so_caixa_46(texto: str) -> bool:
    """O texto (ja pausado) cita 46 mm e nenhuma outra caixa nem pulseira?"""
    m = _CAIXA_46_RX.search(texto)
    return (bool(m) and not _OUTRA_CAIXA_RX.search(texto)
            and not _PULSEIRA_ANTES_RX.search(texto[:m.start()]))


def _modelo_do_texto(linha, texto: str) -> tuple[str, int | None] | None:
    """(linha, geracao) que o TEXTO do vendedor nomeia, quando a IA omitiu.

    So o texto forte (titulo e descricao), nunca os campos do formulario, e so
    com UM modelo nomeado: "Series 10, cambio por Series 11" e "Series 10 o
    Ultra" seguem sem chave, como antes. A linha SE nao e inferida (sai calada
    pelo escopo), e uma linha que a IA disse e o texto contradiz tambem nao.

    O Ultra volta sem geracao: quem a le do texto e `_corroborate`, logo
    depois, com as guardas dele (e sem numero e o Ultra 1, o mais barato).
    """
    nome = _linha_de(linha)
    if nome == "se" or _SE_NO_TEXTO_RX.search(texto):
        return None
    series = {
        int(g) for g in _SERIES_NO_TEXTO_RX.findall(texto)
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


def _corroborate(data: dict, strong: str, weak: str) -> tuple[dict, dict]:
    eff = dict(data)
    ev: dict = {}
    # Duas normalizações do MESMO texto, e a diferença entre elas é o que cada
    # leitura pode atravessar: o eco do modelo e o da caixa passam por cima da
    # pontuação de propósito ("Series 10, 46mm" é um anúncio só), e a geração do
    # Ultra não pode, porque ela sobrepõe a alegação da IA (ver `_texto_pausado`).
    strong_pausado, weak_pausado = _texto_pausado(strong), _texto_pausado(weak)
    strong = _texto(strong)
    weak = _texto(weak)
    tudo = strong + " " + weak
    model = _normalize_model(data.get("linha"), data.get("geracao"))
    if model is None:
        # A IA leu o relogio e deixou a geracao (ou a linha) em branco num
        # anuncio que a ESCREVE ("Apple Watch Series 10 46mm"). Era o maior
        # buraco do perfil: 605 anuncios do acervo (12/2026) sem chave, e sem
        # chave a busca cala o anuncio e a mediana perde o comparavel.
        inferido = _modelo_do_texto(data.get("linha"), strong_pausado)
        if inferido is None:
            return eff, ev
        eff["linha"], eff["geracao"] = inferido
        ev["geracao_do_texto"] = True
        model = _normalize_model(*inferido)
        if model is None:   # o texto nomeia um Series 9 ou anterior
            return eff, ev

    # A GERAÇÃO DO ULTRA vem do texto quando o texto a nomeia, e vem ANTES do
    # eco da alegação por dois motivos que custam dinheiro:
    #
    # - a alegação de Ultra 1 ecoa no "ultra" seco (é o nome comercial do
    #   aparelho de 2022), então um "Apple Watch Ultra 3" lido como Ultra 1
    #   passaria pelo eco sem nada acusar;
    # - a queda para o Ultra 1, quando a alegação não ecoa, disparava mesmo com
    #   o vendedor escrevendo "Ultra 2". Os dois casos fazem o mesmo estrago
    #   duplo: medem o anúncio contra uma variante que não é a dele E
    #   contaminam a mediana do `watch_ultra_1` com aparelho mais caro, o que
    #   faz o Ultra 1 legítimo parecer pechincha (alerta falso, o erro caro).
    #
    # A régua é a mesma da caixa: provado é o texto nomear AQUELA e só aquela.
    # Nomeando outra, ou mais de uma, o texto manda e fica a mais barata.
    lido_do_texto = False
    if _e_ultra(model):
        gers_forte = _geracoes_ultra_no_texto(strong_pausado)
        gers_fraco = _geracoes_ultra_no_texto(weak_pausado)
        gers = gers_forte or gers_fraco
        if gers:
            ev["model"] = ev["geracao"] = "text" if gers_forte else "props"
            # Mais de uma geração nomeada ("Ultra 2, cambio por Ultra 3") não
            # prova nenhuma: fica a mais barata, que é o pior caso. Uma só, e
            # ela manda, tenha a IA acertado ou não.
            eff["geracao"] = min(gers)
            lido_do_texto = True

    if not lido_do_texto:
        # A ordem é a da FORÇA da evidência, e não a do texto: o eco completo da
        # alegação vence em qualquer um dos dois campos antes de qualquer queda,
        # senão um "ultra" seco no título descartaria o "ultra 2" inteiro que
        # está nos atributos estruturados (e, com ele, o teto de confiança que
        # aquela procedência exige).
        rx = _eco_rx(model)
        if rx.search(strong):
            ev["model"] = "text"
        elif rx.search(weak):
            ev["model"] = "props"
        elif _e_ultra(model) and (
            _LINHA_ULTRA_RX.search(strong) or _LINHA_ULTRA_RX.search(weak)
        ):
            # Só a LINHA ecoa, e o texto não nomeia geração nenhuma. Cai para o
            # Ultra 1, que é o nome comercial do aparelho de 2022 e a variante
            # mais barata da linha: o pior caso, que é a régua deste perfil.
            ev["model"] = "text" if _LINHA_ULTRA_RX.search(strong) else "props"
            eff["geracao"] = None
            ev["geracao"] = "none"
        else:
            # A IA disse uma geracao e o vendedor escreveu OUTRA, uma so
            # ("Series 11" lido como 10): vale o texto, como o titulo vence a
            # IA no iPhone. Sem modelo unico no texto, fica sem chave.
            inferido = (None if _e_ultra(model)
                        else _modelo_do_texto(eff.get("linha"), strong_pausado))
            if inferido is None:
                eff["linha"] = None   # sem eco não há chave: fica sem comparável
                ev["model"] = "none"
                return eff, ev
            eff["linha"], eff["geracao"] = inferido
            ev["model"] = "text"
            ev["geracao_do_texto"] = True
            if _normalize_model(*inferido) is None:   # Series 9 ou anterior
                return eff, ev
    if ev.get("model") == "props":
        ev["confidence_cap"] = 0.4

    model = _normalize_model(eff.get("linha"), eff.get("geracao")) or model
    # So quando a geracao veio da PROPRIA caixa (texto sem numero de Series):
    # "Series 10 46mm" com a IA sem caixa segue na regra de sempre.
    if (eff.get("geracao") == _GERACAO_DA_CAIXA_46 and ev.get("geracao_do_texto")
            and not _SERIES_NO_TEXTO_RX.search(strong_pausado)
            and _so_caixa_46(strong_pausado) and data.get("caixa_mm") is None):
        eff["caixa_mm"] = 46   # a caixa que deu a geracao tambem e a variante
        ev["geracao_pela_caixa"] = True
    caixa = _to_int(data.get("caixa_mm"))
    if caixa is not None and not _caixa_provada(model, caixa, tudo):
        eff["caixa_mm"] = None   # _build_keys assume a caixa base
        ev["caixa_mm"] = "none"
    material = _texto(data.get("material"))
    if material in _ECO_MATERIAL and not _ECO_MATERIAL[material].search(tudo):
        eff["material"] = None   # _build_keys assume o alumínio
        ev["material"] = "none"
    # Celular custa mais caro que GPS, então ele é o que a IA tem incentivo a
    # inventar e o campo estruturado a errar.
    #
    # A NEGAÇÃO é lida mesmo quando a IA não preencheu o campo, e só ela: "solo
    # GPS" é como metade dos anúncios de Watch se descreve, e sem isto o
    # aparelho sairia como GPS *assumido* num anúncio em que o vendedor
    # ESCREVEU a palavra, ou seja, o painel mostraria menos evidência do que o
    # anúncio tem. O lado positivo continua exigindo o campo da IA: promover um
    # anúncio a celular só porque o texto cita a palavra é o erro caro (mediana
    # mais alta, desconto aparente, alerta falso).
    if _celular_negado(tudo):
        eff["cellular"] = False   # declaração do vendedor, não suposição
        ev["cellular"] = "negado"
    elif data.get("cellular") and not _tem_celular(tudo):
        eff["cellular"] = None
        ev["cellular"] = "none"
    return eff, ev


# --- Escopo comercial pelo título (espanhol) ---------------------------------
# Modelo fora de escopo nomeado no título: nem vale a requisição do detalhe.
#
# O `\b` depois do "se" NÃO é detalhe: sem ele, `watch\s*se` casaria com o "se"
# de "Apple Watch SEMINUEVO", uma das palavras mais comuns do Wallapop, e o
# anúncio seria descartado antes de qualquer requisição, em silêncio, que é o
# pior jeito de errar neste sistema.
#
# CUSTO ACEITO do terceiro ramo: "apple watch 2 correas" (duas pulseiras) é lido
# como Series 2 e descartado. É um anúncio perdido de vez em quando, contra a
# alternativa de gastar requisição em toda a era pré-2024, que é volume grande e
# constante.
_TITULO_FORA_RX = re.compile(
    r"\bwatch\s*se\b"
    r"|\bseries\s*[1-9]\b(?!\d)"          # series 1..9
    r"|\bwatch\s*(?:serie\s*)?[1-9]\b(?!\d)"
)
# Modelo DENTRO do escopo nomeado no título. Se aparecer, o anúncio segue o
# caminho normal mesmo que também cite um antigo ("Series 10, cambio por 8").
_TITULO_DENTRO_RX = re.compile(
    r"\bseries\s*1[0-9]\b|\bultra\b|\bserie\s*1[0-9]\b"
)


# Palavra do produto no titulo (sem acento, minusculo), com os erros comuns
# medidos em producao ("wach", "wacth", "whatch", "warch", "swach") e o titulo
# que so traz a linha ("Ultra 2", "Series 10"). Ver `palavra_do_produto` em
# base.py.
_PALAVRA_RX = re.compile(
    r"w[ha]*[rtc]+h|wacth|swach|\breloj\b|\bultra\b|\bseries?\s*\d"
)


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
# responder nele, mas o anúncio é espanhol e "no existe" também aparece.
_NEGACAO_DE_MODELO_RX = re.compile(
    r"n[ãa]?o\s+existe|inexistente|n[ãa]?o\s+(?:foi\s+|fue\s+)?lan[çcz]ad"
)
# Distância máxima, em caracteres, entre o modelo e a negação para que a negação
# seja SOBRE ele: sem isto, "el numero de serie no existe, y el vendedor dice
# que es un series 11" (recusa correta) seria lida como negação do Series 11.
_PERTO = 40


def _denied_spec(data: dict) -> str | None:
    """O modelo do catálogo que a IA recusou alegando não existir.

    Isto não é julgamento, é CONTRADIÇÃO: o catálogo é a fonte da verdade sobre
    o que a Apple vende, e a IA de lote foi treinada antes do Series 11 e do
    Ultra 3.

    Só vale para modelo que o catálogo CONHECE (ou aceita por regra, o futuro).
    "Este smartwatch no es un Apple Watch" está certo, e proteger isso
    transformaria a trava em defensora de clone. Modelo fora de escopo (SE,
    Series 9) também não é protegido: recusá-lo não é contradição, e devolver à
    fila só queimaria tentativa.
    """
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


# --- Sinais de desvalorização ------------------------------------------------
# Os padrões COMPARTILHADOS moram em `app/products/senales_es.py`: é o mesmo
# vendedor espanhol escrevendo sobre iPhone, iPad e Watch, e uma cópia por
# perfil garante o pior desfecho (alguém melhora a regex do iCloud num arquivo e
# os outros ficam com a versão velha sem nada acusar).
_GRAVE_RX = senales_es.GRAVE_RX

# O subconjunto DESTE perfil, enumerado. Escrever `tuple(SINAIS)` seria mais
# curto e ERRADO: inverteria o contrato do módulo compartilhado, e a flag que
# uma tarefa futura escrever para outro produto entraria aqui sozinha, mudando o
# que o Watch pontua sem ninguém abrir este arquivo.
#
# Ficam de FORA, e é deliberado: `face_id_inoperante` (o Watch não tem Face ID),
# `trasera_rota` (a traseira é cerâmica/safira e o trinco sem lado declarado já
# desce para a tela, que é o pior caso), `camara_o_audio` (não tem câmera) e
# `pantalla_cambiada` (não existe mercado de tela genérica de Watch: o que se
# troca é o módulo inteiro, e aí o vendedor diz outra coisa).
_FLAGS = (
    "icloud_bloqueado",
    # O Watch celular tem IMEI e pode ser bloqueado pela operadora. A flag não
    # pesa (é grave, e grave zera pela condição), mas sem ela o anúncio seria
    # zerado por `_GRAVE_RX` sem nada explicar o motivo no painel.
    "imei_bloqueado",
    "no_enciende",
    "piezas",
    "mojado",
    "pantalla_rota",
    # A bateria do Watch é o consumível que define o preço dele. O sinal nasceu
    # AQUI, como padrão próprio, e mudou para a tabela compartilhada quando o
    # perfil do Ray-Ban Meta (T1.11) passou a precisar dele: é a regra do módulo
    # comum, e ela é o que faz melhorar a regex repontuar os dois produtos.
    "bateria_degradada",
    "precintado_o_garantia",
)

_text_flags_compartilhados = senales_es.construir_text_flags(_FLAGS)

# Os sinais que só existem NESTE produto, e por isso não moram na tabela
# compartilhada: nenhum outro perfil Apple tem correa.
#
# (flag, padrão, aplica_guarda_de_negação). A guarda NÃO se aplica quando o
# defeito É a negação: "sin correa" quer dizer que ela não vem, e aplicá-la ali
# apagaria exatamente o sinal que se quer pegar.
#
# `bateria_degradada` ESTAVA aqui e MUDOU para `senales_es` na T1.11, quando o
# perfil do Ray-Ban Meta passou a precisar dela: é a regra do módulo
# compartilhado (o sinal muda de casa em vez de ser copiado), e vale para o
# próximo também, com teste que avisa se o nome passar a existir nos dois
# lugares.
_SINAIS_WATCH: tuple[tuple[str, "re.Pattern[str]", bool], ...] = tuple(
    (nome, re.compile(padrao), guarda)
    for nome, padrao, guarda in (
        ("sin_correa", r"sin\s*correa", False),
    )
)


def _text_flags(texto: str) -> list[str]:
    """Sinais lidos direto do TEXTO do vendedor, das duas procedências.

    Roda sobre título mais descrição COMPLETA, e é aí que ela ganha do prompt: a
    IA só enxerga os primeiros 700 caracteres, e o "sin correa" costuma estar
    depois disso. Sendo código puro, roda de novo em cada rescore de graça
    (ADR 0001 da OLX).
    """
    t = (texto or "").lower()
    flags = _text_flags_compartilhados(t)
    for nome, rx, guarda in _SINAIS_WATCH:
        # O `not in` não é enfeite: a mesma flag pode ganhar um segundo padrão
        # depois, e sem ele o peso seria descontado em dobro.
        if nome not in flags and senales_es.afirmado(rx, t, guarda):
            flags.append(nome)
    return flags


# Pesos em pontos do score (0-100), do brief. As flags GRAVES não aparecem aqui
# de propósito: elas zeram pela condição, e somar peso seria descontar duas
# vezes a mesma coisa.
#
# `pantalla_rota` (-10) pesa como no iPad e não como no iPhone (-8): a tela do
# Watch é colada ao corpo e a troca custa quase o preço do aparelho usado, então
# aqui ela não é a oportunidade de revenda que é no iPhone.
_PESOS: dict[str, int] = {
    "pantalla_rota": -10,
    "bateria_degradada": -6,
    "sin_correa": -2,
    "precintado_o_garantia": 3,
}


def _score_penalty(ext: dict) -> float:
    """Soma dos sinais. Sem saúde de bateria numérica: o anúncio de Watch quase
    nunca a cita, e o campo viraria o `battery_cycles` que base.py registra
    (extraído, gravado e nunca consultado)."""
    return float(sum(_PESOS.get(f, 0) for f in ext.get("flags") or []))


PROFILE = ProductProfile(
    key="watch",
    display_name="Apple Watch",
    display_name_plural="Apple Watches",
    noun="Apple Watch",
    prompt_rules=_PROMPT_RULES,
    extra_fields=_EXTRA_FIELDS,
    build_keys=_build_keys,
    unknown_spec=_unknown_spec,  # sem isto uma linha nova sumiria calada (ADR 0018)
    denied_spec=_denied_spec,    # sem isto a recusa em bloco mata o lote (ADR 0019)
    grave_defect_rx=_GRAVE_RX,
    text_flags=_text_flags,
    score_penalty=_score_penalty,
    out_of_scope=_out_of_scope,
    palavra_do_produto=_PALAVRA_RX,
    label=_label,
    corroborate=_corroborate,
    spec_props=("brand", "model", "condition"),
    # Decisão 3 da spec: o Apple Watch tem piso próprio de 60 EUR. O piso padrão
    # (100) foi calibrado com iPhone e MacBook, e aqui apagaria comparável
    # legítimo: o piso existe contra preço SIMBÓLICO, o "escríbeme", não contra
    # produto barato.
    ref_price_floor_eur=60,
    example_url=(
        "https://es.wallapop.com/search?keywords=apple%20watch%20series%2010"
        "&min_sale_price=150"
    ),
)

register(PROFILE)
