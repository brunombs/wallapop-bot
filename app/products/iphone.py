"""Perfil de produto: iPhone (Wallapop, corte na geracao 13).

O MECANISMO veio do perfil equivalente da OLX (catalogo por regra em vez de
tabela, corroboracao com eco, sinais com guarda de negacao, pesos calibrados
pelo dono). O que muda aqui e a plataforma e o idioma: o corte sobe para a
geracao 13 (decisao da secao 2 da spec), os sinais e as red flags falam
ESPANHOL (quem escreve o anuncio e um vendedor espanhol), e o formulario do
Wallapop oferece valores exatos de capacidade, nao faixas de filtro.

A chave de variante e {modelo}_{capacidade}, ex: iphone_13_128; a saude da
bateria entra como ajuste monetario da referencia.

Os catalogos, regexes e pesos abaixo vem do brief da tarefa (T1.7) e estao
preservados como foram escritos, porque eles sao a fonte.
"""
from __future__ import annotations

import re

from app.products import senales_es
from app.products.base import ProductProfile, register

# --- Catalogo derivado ------------------------------------------------------
# O catalogo e uma REGRA, nao uma tabela escrita a mao: a tabela fechada da OLX
# tinha 32 linhas e ja nascia velha (a linha 17 inteira saia sem chave, sem
# score e sem alerta, em silencio). Com a regra, a geracao seguinte funciona
# sem ninguem abrir este arquivo.

# Escopo (decisao do dono, secao 2 da spec): iPhone 13 em diante. O que fica
# abaixo e reconhecido e ignorado de proposito (ver `_out_of_scope` e
# `_unknown_spec`). O SE inteiro fica fora por CONSEQUENCIA: nenhum SE tem
# geracao >= 13, e nao ha entrada nominal para ele.
_GEN_MIN = 13
# A maior geracao que a Apple LANCOU e que este catalogo conhece de fato.
# Uma pequena folga acima disto e tratada como REAL (a Apple lanca uma por ano)
# e herda a capacidade base desta linha: e o que faz o iPhone 18 funcionar no
# dia em que aparecer no Wallapop.
_GEN_MAX_CONHECIDA = 17
# Mantem o auto-suporte por cerca de dois ciclos anuais, sem transformar um
# numero mal extraido ("iPhone 47") em produto real.
_GEN_FOLGA_FUTURA = 2
_GEN_MAX_PLAUSIVEL = _GEN_MAX_CONHECIDA + _GEN_FOLGA_FUTURA

# Excecao comercial (spec dos alvos de compra, 30/08/2026): a geracao 12 entra
# APENAS nos sufixos Pro e Pro Max, que sao os que o dono compra. iPhone 12 e
# 12 mini continuam fora, e continuam saindo CALADOS (ver `_MODELO_ANTIGO_RX`):
# silencio deliberado, nao catalogo incompleto.
_GEN_EXCECAO = 12
_SUFIXOS_DA_EXCECAO = frozenset({"pro", "pro_max"})


def _no_escopo(gen: int, sufixo: str) -> bool:
    """A geracao/sufixo interessa comercialmente?

    Uma funcao, e nao a comparacao solta repetida em dois lugares: ela era
    `_GEN_MIN <= gen <= _GEN_MAX_PLAUSIVEL` em `_normalize_model` E em
    `_base_storage`, e uma excecao aplicada so num dos dois produziria chave
    sem capacidade base — a variante fantasma que o comentario do `_snap_storage`
    documenta.
    """
    if gen == _GEN_EXCECAO:
        return sufixo in _SUFIXOS_DA_EXCECAO
    return _GEN_MIN <= gen <= _GEN_MAX_PLAUSIVEL


_ANO_POR_GERACAO = {13: 2021, 14: 2022, 15: 2023, 16: 2024, 17: 2025}

# Modelos sem numero de geracao no nome: chave -> (base GB, ano). O Air e
# "iPhone Air", nao "iPhone 17 Air".
_NOMINAIS: dict[str, tuple[int, int]] = {
    "iphone_air": (256, 2025),
}

_SUFIXOS = ("mini", "plus", "pro_max", "pro", "air", "e")  # mais longo primeiro
_MODEL_RX = re.compile(rf"^iphone_(\d{{1,3}})(?:_({'|'.join(_SUFIXOS)}))?$")

# 64 fica como degrau de ARREDONDAMENTO (o vendedor ainda escreve errado), mas
# nenhum modelo do escopo tem 64 de base; 2048 e o topo do 17 Pro Max.
_STORAGES = (64, 128, 256, 512, 1024, 2048)


def _canonizar(model: str) -> str:
    """Grafia livre de anuncio -> forma canonica, sem julgar escopo."""
    m = model.strip().lower().replace("-", "_")
    m = re.sub(r"\s+", "_", m)
    m = re.sub(r"^iphone(?=[0-9a-z])", "iphone_", m)
    # Separa numero de letra, que e a grafia colada do titulo de anuncio:
    # "13promax" -> "13_promax", "14plus" -> "14_plus", "16e" -> "16_e".
    m = re.sub(r"(\d)(?=[a-z])", r"\1_", m)
    m = m.replace("promax", "pro_max")  # depois da separacao: "13_promax"
    if not m.startswith("iphone"):
        m = "iphone_" + m  # aceita "13_pro", "air" isolados
    m = m.replace("iphone_iphone", "iphone")
    return re.sub(r"_+", "_", m).strip("_")


def _parse_model(model_key: str) -> tuple[int, str] | None:
    """Chave canonica -> (geracao, sufixo). None para nominais e para lixo."""
    match = _MODEL_RX.match(model_key)
    if match is None:
        return None
    return int(match.group(1)), match.group(2) or ""


def _normalize_model(model: str | None) -> str | None:
    """Grafia de anuncio -> chave canonica, ou None se estiver fora do escopo.

    Devolver None para o iPhone 12 e DELIBERADO e nao e a mesma coisa que
    devolver None para "galaxy_s24": quem separa os dois casos e
    `_unknown_spec`, para que o modelo antigo saia calado e o modelo
    desconhecido apareca no painel (ADR 0018 da OLX).
    """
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
    """Capacidade que a Apple vende de fabrica na configuracao mais barata.

    Assumir a BASE quando o anuncio nao informa e a mesma regua da
    corroboracao textual: a config mais barata e o pior caso, e preco bom no
    pior caso e preco bom de verdade.
    """
    if model_key in _NOMINAIS:
        return _NOMINAIS[model_key][0]
    parsed = _parse_model(model_key)
    if parsed is None:
        return None
    gen, sufixo = parsed
    if not _no_escopo(gen, sufixo):
        return None
    # Geracao plausivelmente futura cai aqui junto com a 17: herda 256. Se a
    # Apple subir a base numa geracao futura, a correcao e UMA linha.
    if gen >= 17:
        return 256
    if gen in (15, 16) and sufixo == "pro_max":
        return 256
    return 128  # 13, 14, e as demais configuracoes de 15 e 16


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


def _storage_acima_do_catalogo(data: dict) -> int | None:
    """Capacidade bruta acima de qualquer configuracao real conhecida."""
    bruto = _to_int(data.get("storage_gb"))
    return bruto if bruto is not None and bruto > max(_STORAGES) else None


_STORAGE_GB_RX = re.compile(
    rf"\b({'|'.join(str(gb) for gb in _STORAGES)})\s*g(?:b)?\b"
)
_STORAGE_TB_RX = re.compile(r"\b([12])\s*t(?:b)?\b")
_STORAGE_CONFLICT = "_storage_conflict"


def _storages_declarados(texto: str) -> set[int]:
    """Capacidades reais citadas com unidade, normalizadas para GB."""
    encontrados = {int(m.group(1)) for m in _STORAGE_GB_RX.finditer(texto)}
    encontrados.update(
        int(m.group(1)) * 1024 for m in _STORAGE_TB_RX.finditer(texto)
    )
    return encontrados & set(_STORAGES)


# Modelo que EXISTE e que o bot conhece, mas que esta fora do escopo por
# decisao comercial. Reconhecer e o que permite ficar calado: sem isto, todo
# iPhone 12 viraria "catalogo incompleto" no painel e afogaria o aviso que o
# ADR 0018 criou.
#
# A geracao 12 aparece aqui SEM os sufixos pro/pro_max de proposito: eles
# entraram no escopo (ver `_no_escopo`) e nao passam mais por este caminho —
# `_unknown_spec` ja devolve None antes, pelo `_normalize_model`. Deixa-los na
# alternancia nao mudaria o comportamento hoje, mas escreveria no arquivo uma
# afirmacao falsa sobre o escopo.
_MODELO_ANTIGO_RX = re.compile(
    r"^iphone_(?:(?:[1-9]|1[01])(?:_(?:mini|plus|pro_max|pro|e))?"
    r"|12(?:_(?:mini|plus|e))?"
    r"|x|xr|xs|xs_max|se(?:_[1-9])?)$"
)


def _unknown_spec(data: dict) -> str | None:
    """A especificacao que o catalogo nao reconheceu.

    Os destinos de uma especificacao que nao vira chave determinam o que o
    painel mostra:

    - geracao 12 ou anterior (e todo SE): fora de escopo por decisao, silencio;
    - ate duas geracoes acima da conhecida: tratada como real, vira chave;
    - geracao distante, capacidade absurda ou contraditoria: aviso explicito;
    - qualquer outro modelo: aqui, que e o caso do ADR 0018.
    """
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
        # Duas capacidades declaradas: a capacidade e duvida, o modelo nao.
        # A chave grossa segue servindo a mediana e as listas `modelo*`.
        return None, model, []
    if _storage_acima_do_catalogo(data) is not None:
        return None, None, []
    assumed: list[str] = []
    storage = _snap_storage(_to_int(data.get("storage_gb")))
    base = _base_storage(model)
    # PISO por modelo. `_snap_storage` arredonda para o degrau mais proximo da
    # lista GLOBAL, entao ela conserta o dedo errado do vendedor (265 -> 256)
    # mas aceita capacidade que a Apple nunca vendeu NAQUELE modelo: um
    # "iPhone 17 128GB" ficaria sendo 128, e o 17 comeca em 256.
    #
    # Capacidade abaixo da base nao e configuracao rara, e dado errado. E o
    # estrago nao e no anuncio, e na REGUA: a chave inexistente vira uma
    # variante propria e passa a ser o preco de referencia de si mesma (o
    # `iphone_17_128` fantasma medido na OLX em 02/08/2026: 11 anuncios, um
    # iPhone 13 e um iPhone 15 lidos como 17, mediana apoiada em anuncios que
    # nao eram do produto).
    #
    # O piso e a base, e nao a lista de capacidades REAIS de cada modelo,
    # porque a base ja e o que o catalogo sabe responder para toda a linha,
    # inclusive geracao plausivelmente futura. No lado de CIMA, o maior degrau
    # global conhecido e uma fronteira objetiva: ultrapassa-lo seria inventar.
    if storage is None:
        storage = base
        assumed.append("capacidade")
    elif base is not None and storage < base:
        storage = base
        assumed.append("capacidade")
    return f"{model}_{storage}", model, assumed


def _label(variant_key: str | None) -> str:
    if not variant_key:
        return "iPhone nao identificado"
    parts = variant_key.split("_")
    # O ultimo trecho so e capacidade se for um valor real de armazenamento,
    # senao e o numero do modelo (ex: fallback_key "iphone_13", onde 13 e o
    # modelo, nao 13GB).
    storage = None
    if len(parts) > 1 and parts[-1].isdigit() and int(parts[-1]) in _STORAGES:
        storage = int(parts[-1])
        parts = parts[:-1]
    # "iphone_16_e" -> "iPhone 16e": a Apple escreve colado e o vendedor copia.
    if len(parts) > 1 and parts[-1] == "e" and parts[-2].isdigit():
        parts = parts[:-2] + [parts[-2] + "e"]
    name = " ".join({"iphone": "iPhone"}.get(p, p.capitalize()) for p in parts)
    if storage:
        name += f" {storage}GB"
    return name


def _modelos_do_catalogo(anos=None, nominais=None) -> list[tuple[str, int]]:
    """(rotulo humano, ano) de tudo que o catalogo afirma existir.

    Derivado, nao escrito a mao: o modelo que entrar no catalogo passa a ser
    afirmado sozinho. Prosa modelo a modelo so protege o modelo que alguem
    lembrou de citar (a licao do Neo, ADR 0018 da OLX).

    Gera combinacoes que a Apple nao vendeu (nao existe "iPhone 13e"). E
    deliberado: a frase serve para AFIRMAR que a linha existe, e afirmar demais
    nunca causou recusa; o que causa recusa e a IA achar que o modelo e golpe.
    """
    anos = _ANO_POR_GERACAO if anos is None else anos
    nominais = _NOMINAIS if nominais is None else nominais
    out: list[tuple[str, int]] = []
    for gen, ano in anos.items():
        for sufixo in ("", "mini", "e", "plus", "pro", "pro_max"):
            chave = f"iphone_{gen}" + (f"_{sufixo}" if sufixo else "")
            if _normalize_model(chave) is None:
                continue
            # O modelo "e" sai no ano SEGUINTE ao da linha, sempre: o 16e e de
            # fevereiro de 2025 (linha 16 = 2024) e o 17e de 11/03/2026 (linha
            # 17 = 2025). Errar essa data e o que a frase existe para
            # consertar, ja que a recusa que ela combate e "o ano e futuro".
            out.append((_label(chave), ano + 1 if sufixo == "e" else ano))
    for chave, (_base, ano) in nominais.items():
        out.append((_label(chave), ano))
    return out


def _frase_modelos_reais(anos=None, nominais=None) -> str:
    """Lista os modelos com o ano, para o prompt AFIRMAR que existem."""
    modelos = _modelos_do_catalogo(anos, nominais)
    return ", ".join(f"{r} ({a})" for r, a in sorted(modelos, key=lambda x: (x[1], x[0])))


# A IA de lote foi treinada antes do iPhone 17, e recusa em BLOCO: no MacBook
# da OLX isso custou 388 anuncios e 24 lotes com 80-100% de recusa (ADR 0019).
# Listar o modelo no campo `model` nao basta: o prompt AFIRMA que ele existe.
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
- `positives`: factura, garantia Apple ou AppleCare ativa, caja e acessorios, \
precintado, bateria recem-trocada em servico oficial.
- Registre em `inconsistencies` divergencias entre titulo, descricao e campos \
estruturados (ex: titulo "13 Pro" mas campo diz "13")."""

_EXTRA_FIELDS = {
    "model": {"type": "string"},
    "storage_gb": {"type": "integer"},
    "battery_health_pct": {"type": "integer"},
    "color": {"type": "string"},
}


# "iphone 15 pro max", "iphone15promax", "iphone 16e". O sufixo mais longo
# vem primeiro na alternancia.
_MODELO_NO_TEXTO = re.compile(
    r"\biphone[\s\-]*(\d{1,2})[\s\-]*(pro[\s\-]*max|pro|plus|mini|max|e)?\b")


def _modelo_do_texto(texto: str) -> str | None:
    """O unico modelo de iPhone que o texto nomeia, ou None.

    Dois modelos diferentes ("13 Pro Max y 15", "cambio por 16") nao decidem:
    a IA ou o silencio continuam valendo.
    """
    achados = set()
    for gen, sufixo in _MODELO_NO_TEXTO.findall(texto or ""):
        sufixo = re.sub(r"[\s\-]+", "_", sufixo or "")
        if sufixo == "max":  # "iphone 15 max" e o Pro Max
            sufixo = "pro_max"
        chave = f"iphone_{gen}" + (f"_{sufixo}" if sufixo else "")
        achados.add(chave)
    if len(achados) != 1:
        return None
    return _normalize_model(achados.pop())


def _corroborate(data: dict, strong: str, weak: str) -> tuple[dict, dict]:
    """Modelo exige eco no texto/campo ("13 pro", "air"...); capacidade sem eco
    cai para a base do modelo (mais barata).

    Diferenca de plataforma, a mais facil de esquecer: o formulario do Wallapop
    oferece valores EXATOS (`storage_capacity: "64gb"`), nao faixas de filtro
    como a OLX ("ate 128 GB", "256 GB ou maior"). O `_sem_faixas` daquele
    perfil NAO e portado, porque nao ha rotulo de faixa a apagar; o eco
    continua obrigatorio porque o campo e auto-preenchivel e mente (ADR 0022).
    """
    eff = dict(data)
    ev: dict = {}
    strong = (strong or "").lower()
    weak = (weak or "").lower()
    if not (data.get("model") or "").strip():
        # A IA as vezes devolve a capacidade e omite o modelo (508 iPhones em
        # 7 dias, 12/2026, "iPhone 15 Pro Max 256GB" calado como fora da
        # variante). O texto do vendedor preenche, se nomear um modelo so.
        inferido = _modelo_do_texto(strong)
        if inferido is not None:
            data = {**data, "model": inferido}
            eff["model"] = inferido
            ev["model_inferido"] = True
    model = _normalize_model(data.get("model"))
    if model is not None:
        # "iphone_13_pro" -> precisa de "13 pro" (ou "13pro") no texto;
        # "iphone_air" -> "air".
        sig = model.removeprefix("iphone_").replace("_", r"[\s\-]*")
        parsed = _parse_model(model)
        if parsed is not None and not parsed[1]:
            # Modelo SEM sufixo (iphone_13, iphone_14, ...): o sinal e so o
            # numero, e numero solto casa com QUALQUER numero avulso do
            # anuncio (garantia, meses, fotos), corroborando modelo errado
            # (fix pos-decisao do dono, T1.7). Exige "iphone" colado ao
            # numero, e nega o eco quando o numero e seguido de um sufixo
            # conhecido (`_SUFIXOS`): "13 pro max" e evidencia de OUTRO
            # modelo, nao do 13 base.
            sufixos_txt = "|".join(s.replace("_", r"[\s\-]*") for s in _SUFIXOS)
            eco_rx = re.compile(
                rf"\biphone[\s\-]*{sig}\b(?![\s\-]*(?:{sufixos_txt})\b)"
            )
        else:
            eco_rx = re.compile(rf"\b{sig}\b")
        if ev.get("model_inferido") or eco_rx.search(strong):
            # O inferido ja saiu do texto: o eco esta garantido.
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
        # Nao escolhe entre a palavra do vendedor e o campo estruturado quando
        # o proprio anuncio declara duas capacidades reais diferentes.
        eff[_STORAGE_CONFLICT] = True
        ev["storage_gb"] = "conflict"
        return eff, ev

    gb = _to_int(data.get("storage_gb"))
    # O eco em TB vale para os DOIS degraus que a Apple vende assim (1 TB e
    # 2 TB): ninguem escreve "2048 gb" num anuncio, e sem isto o aparelho mais
    # caro da linha cairia para a capacidade base e seria pontuado (e viraria
    # referencia) na mediana do 256.
    #
    # E o eco e procurado no valor CRU da IA e no degrau CANONICO: o LLM
    # devolve 2000 para "2TB" e 500 para "512GB", e com o numero cru a conta do
    # TB daria `2000 // 1024 == 1` (procuraria "1 tb", que nao existe no
    # anuncio). O `eff` continua com o valor cru: quem normaliza e
    # `_build_keys`, que ja chama `_snap_storage` para montar a chave.
    degraus = {v for v in (gb, _snap_storage(gb)) if v}
    if gb is not None and not any(
        re.search(rf"\b{v}\s*gb?\b", strong + " " + weak)
        or (v in (1024, 2048) and re.search(rf"\b{v // 1024}\s*tb\b", strong))
        for v in degraus
    ):
        eff["storage_gb"] = None  # _build_keys assume a capacidade base
        ev["storage_gb"] = "none"
    return eff, ev


# Modelo fora de escopo nomeado no titulo. A alternancia poe os numeros de dois
# digitos antes dos de um, e o `\b` no fim impede que "iPhone 12" case com o
# ramo de um digito.
#
# O `\b` depois do "se" NAO e detalhe: sem ele, `iphone\s*se` casaria com o
# "se" de "iPhone SEMINUEVO", uma das palavras mais comuns do Wallapop, e o
# anuncio seria descartado antes de qualquer requisicao, em silencio, que e o
# pior jeito de errar neste sistema. O `s?` cobre o 6s/5s/4s.
_TITULO_FORA_RX = re.compile(
    r"\biphone\s*(?:1[0-2]|[1-9])s?\b"
    r"|\biphone\s*(?:x|xr|xs)\b"
    r"|\biphone\s*se\b"
)
# Modelo DENTRO do escopo nomeado no titulo. Se aparecer, o anuncio segue o
# caminho normal mesmo que tambem cite um antigo ("iPhone 13, cambio por 11").
#
# O ramo do 12 Pro vem PRIMEIRO e e o que salva o alvo: `_TITULO_FORA_RX` casa
# "iphone 12" e, sem esta linha, todo anuncio de 12 Pro seria descartado antes
# da requisicao de detalhe — o alvo inteiro nasceria mudo, sem erro e sem log.
# `\biphone\s*12\s*pro\b` cobre tambem o "12 Pro Max", por prefixo.
_TITULO_DENTRO_RX = re.compile(
    r"\biphone\s*12\s*pro\b"
    r"|\biphone\s*(?:1[3-9]|[2-9]\d)\b"
    r"|\biphone\s*air\b"
)


# Palavra do produto no titulo (sem acento, minusculo), com os erros comuns
# medidos em producao ("ipone", "ihpone", "iphon") e o titulo que so traz o
# modelo ("15 Pro Max", "Phone 16 pro"). Ver `palavra_do_produto` em base.py.
# O titulo so com o modelo nao vale quando cita outra marca: "Xiaomi 12 Pro"
# e o anuncio que mais aparece na busca "iphone 12 pro".
_OUTRA_MARCA = (r"xiaomi|redmi|poco|samsung|galaxy|oppo|realme|huawei|honor"
                r"|oneplus|motorola|moto|pixel|vivo|nothing|tcl|zte")
_PALAVRA_RX = re.compile(
    r"i\s*-?\s*ph?o?ne?|ipho|ifone|ihpone|ihone|ipone|iphne"
    rf"|^(?!.*\b(?:{_OUTRA_MARCA})\b).*(?:\bphone\b"
    r"|\b1[2-9]\s*(?:pro|plus|mini|max)\b|\b1[6-9]e\b|\bpro\s*max\b)"
)


def _out_of_scope(titulo: str | None) -> bool:
    """O titulo nomeia SO modelo antigo? Entao nem vale a requisicao do detalhe.

    Olha so o TITULO, de proposito: os campos estruturados sao auto-preenchidos
    e ja mentiram chip na OLX (ADR 0022), e pular um anuncio por causa deles
    seria perder uma oportunidade sem nunca saber que ela existiu.

    Conservador: titulo sem modelo, ambiguo, ou que cite os dois, segue o
    caminho normal. Uma requisicao custa orcamento; um negocio perdido custa o
    negocio.
    """
    t = (titulo or "").lower()
    return bool(_TITULO_FORA_RX.search(t)) and not _TITULO_DENTRO_RX.search(t)


# --- Sinais de desvalorizacao ------------------------------------------------
# Os PADROES moram em `app/products/senales_es.py`, porque o vocabulario do
# vendedor espanhol e o mesmo em todo produto Apple e uma copia por perfil
# garante o pior desfecho: melhorar a regex do iCloud aqui repontuaria o
# historico do iPhone de graca no rescore seguinte e deixaria iPad, Watch e
# Ray-Ban com a versao velha, sem nada acusar a diferenca.
#
# O que continua sendo DESTE perfil e o que sempre foi por perfil: quais sinais
# valem e quanto cada um pesa.
_GRAVE_RX = senales_es.GRAVE_RX

# O subconjunto DESTE perfil, enumerado. Hoje ele coincide com a tabela inteira
# (Face ID e vidro traseiro existem no iPhone), e escrever `tuple(SINAIS)` seria
# mais curto e ERRADO: inverteria o contrato do modulo compartilhado, e a flag
# que uma tarefa futura escrever para Watch ou Ray-Ban entraria aqui sozinha,
# mudando o que o iPhone pontua sem ninguem abrir este arquivo.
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

# Pontos ficam apenas para sinais positivos que nao representam reparo. Defeito
# recuperavel usa a tabela monetaria abaixo; defeito grave zera pela condicao.
_PESOS: dict[str, int] = {
    "precintado_o_garantia": 3,
}

# Custos/desvalorizacoes conservadores para o piloto, em euros. Ao contrario
# dos antigos pontos arbitrarios, estes valores reduzem o PRECO-ALVO antes da
# margem. Agrupamos sinais da mesma peca para nao cobrar duas telas quando o
# anuncio diz ao mesmo tempo "rota" e "no original".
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
        (_REFERENCE_DISCOUNTS_EUR[f]
         for f in ("pantalla_cambiada", "pantalla_rota") if f in flags),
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
    """Bonus comercial que nao representa custo de reparo.

    Custos e desvalorizacoes agora saem da referencia por
    `_reference_discount_eur`; deixa-los tambem aqui cobraria o defeito duas
    vezes. Saude ausente ou entre 80% e 94% continua neutra.
    """
    total = float(sum(_PESOS.get(f, 0) for f in ext.get("flags") or []))
    saude = _to_int(ext.get("battery_health_pct"))
    if saude is not None and saude >= 95:
        total += 3
    return total


# Distancia maxima, em caracteres, entre o modelo e a negacao para que a
# negacao seja SOBRE ele: sem isto, "el numero de serie no existe, y el
# vendedor dice que es un iphone 17" (recusa correta) seria lida como negacao
# do 17.
#
# A negacao aceita as DUAS linguas: o prompt e escrito em pt-BR e a IA pode
# responder nele, mas o anuncio e espanhol e "no existe" tambem aparece. O
# `n[ãa]?o` cobre "no", "nao" e "não" de uma vez.
_NEGACAO_DE_MODELO_RX = re.compile(
    r"n[ãa]?o\s+existe|inexistente|n[ãa]?o\s+(?:foi\s+|fue\s+)?lan[çcz]ad"
)
_PERTO = 40


def _denied_spec(data: dict) -> str | None:
    """O modelo do catalogo que a IA recusou alegando nao existir.

    Isto nao e julgamento, e CONTRADICAO: o catalogo e a fonte da verdade sobre
    o que a Apple vende, e a IA de lote foi treinada antes do iPhone 17. Quando
    ela diz "el iphone 17 no existe", a errada e ela.

    So vale para modelo que o catalogo CONHECE. "Galaxy S24 no es un iPhone"
    esta certo, e proteger isso transformaria a trava em defensora de clone.
    Modelo fora de escopo (iPhone 12) tambem nao e protegido: recusa-lo nao e
    contradicao, e devolver a fila so queimaria tentativa.
    """
    if data.get("is_target"):
        return None
    modelo = _normalize_model(data.get("model"))
    if modelo is None:
        return None
    # "iphone_17_pro" -> aceita "iphone 17 pro", "17 pro", "17-pro"; e
    # "iphone_17_e" -> aceita "17 e" e "17e", que e como a Apple escreve.
    sig = modelo.removeprefix("iphone_").replace("_", r"[\s\-]*")
    alvo = re.compile(rf"\b{sig}\b")
    for item in data.get("inconsistencies") or []:
        texto = str(item).lower()
        neg = _NEGACAO_DE_MODELO_RX.search(texto)
        if not neg:
            continue
        for m in alvo.finditer(texto):
            if min(abs(m.start() - neg.end()), abs(neg.start() - m.end())) <= _PERTO:
                return modelo
    return None


PROFILE = ProductProfile(
    key="iphone",
    display_name="iPhone",
    display_name_plural="iPhones",
    noun="iPhone",
    prompt_rules=_PROMPT_RULES,
    extra_fields=_EXTRA_FIELDS,
    build_keys=_build_keys,
    unknown_spec=_unknown_spec,  # sem isto um modelo novo sumiria calado (ADR 0018)
    denied_spec=_denied_spec,    # sem isto a recusa em bloco mata o lote (ADR 0019)
    grave_defect_rx=_GRAVE_RX,
    text_flags=_text_flags,
    score_penalty=_score_penalty,
    reference_discount_eur=_reference_discount_eur,
    out_of_scope=_out_of_scope,
    palavra_do_produto=_PALAVRA_RX,
    label=_label,
    corroborate=_corroborate,
    spec_props=("brand", "model", "storage_capacity", "color", "condition"),
    # Decisao 3 da spec: o iPhone mantem o piso padrao de 100 EUR (nada da
    # linha custa menos; abaixo disso e preco simbolico, o "escribeme").
    ref_price_floor_eur=100,
    example_url="https://es.wallapop.com/search?keywords=iphone%2015&min_sale_price=200",
)

register(PROFILE)
