"""Perfil de produto: Ray-Ban Meta (Wallapop, corte da seção 2).

Não veio da OLX (lá não existe perfil de óculos). O MECANISMO é o dos perfis
Apple deste repositório, e o molde é o do Watch: catálogo fechado com futuro
aceito por regra, corroboração por eco, negação atada à frase e a lista de ruído
depois do numeral. O vendedor é o mesmo espanhol, então os sinais graves e a
tabela de sinais compartilhada (`app/products/senales_es.py`) valem inteiras.

O que muda, e é a razão de o arquivo existir:

- A DECISÃO CENTRAL, do dono (06/08): sem prova de geração no TEXTO, o anúncio
  não vira chave e não vira alerta, e é contado no painel como "geração não
  declarada" (`_unknown_spec`). É o inverso do silêncio dos outros perfis: lá o
  modelo fora do corte sai calado porque a decisão comercial já o descartou;
  aqui o anúncio pode ser exatamente o produto que interessa e mesmo assim
  ficar sem chave, porque o vendedor não disse a geração. O contador existe
  para essa diferença aparecer, em vez de o produto sumir em silêncio.

  O motivo é de dinheiro: gen 1 (2023) e gen 2 (setembro de 2025) são
  fisicamente parecidas e têm preços bem diferentes. Deduzir a geração pela
  data do anúncio ou pelo preço mediria uma gen 1 contra a mediana da gen 2,
  que é mais alta, e transformaria preço normal em desconto aparente. Alerta
  falso é o erro caro deste sistema; silêncio é o barato.

- A LENTE não entra na chave. Três armações vezes quatro lentes são doze
  células num mercado que no Wallapop inteiro tem algumas dezenas de anúncios
  por mês: cada variante ficaria abaixo do mínimo de comparáveis e muda para
  sempre. Ela vira flag informativa (`lente_{tipo}`, peso 0), que conta a
  história no alerta sem fatiar a régua.

- O STORAGE não existe como eixo. Toda Ray-Ban Meta é 32GB, e um eixo que não
  discrimina preço só teria como efeito partir a amostra.

A chave de variante é `rayban_meta_{gen}_{armacao}` (a armação só com eco) e a
de fallback é `rayban_meta_{gen}`.

CONTRATO com quem monta o texto forte (título + descrição): use
`base.texto_forte`, nunca um `" ".join`. Juntar os dois campos com espaço apaga
o limite entre eles, e um título terminado em "última gen" seguido de uma
descrição começada em "2 pares disponibles" vira "gen 2" e cunha uma geração que
o anúncio não declarou (ver `_texto_pausado`).

RESÍDUO HERDADO, e por que ele não alcança este perfil: no perfil GENÉRICO
(T1.6), "gafas meta rayban" ainda canoniza para `ray_ban_meta_ray_ban` e "meta
ray ban" para `meta_ray_ban`, ou seja, o mesmo produto em chaves diferentes. A
chave DESTE perfil não passa pelo vocabulário canônico: ela é montada a partir
da geração do catálogo, e o nome comercial não entra nela em grafia nenhuma.
Anúncio real de Ray-Ban Meta analisado por este perfil chega a uma família de
chave só, escreva o vendedor o que escrever.

O catálogo, os cortes, as regexes e os pesos abaixo vêm do brief da tarefa
(T1.11) e estão preservados como foram escritos, porque eles são a fonte.
"""
from __future__ import annotations

import re
import unicodedata

from app.products import senales_es
from app.products.base import ProductProfile, register, texto_forte

# --- Catálogo ---------------------------------------------------------------
_GEN_MIN = 2
_GEN_MAX_CONHECIDA = 3            # gen 4+ aceita por regra quando anunciada
# O que cada geração é, para quem for mexer no corte. A gen 1 está aqui de
# propósito, mesmo fora do escopo: é ela que explica o corte (hardware de 2023
# contra o de 2025) e é a que a leitura de geração reconhece para sair CALADA
# em vez de virar "catálogo incompleto". A gen 3 entrou em 12/2026 (primeiro
# anúncio no acervo em 16/09/2026); `test_a_maior_conhecida_e_a_do_catalogo`
# cobra o teto junto.
_ANO_POR_GERACAO = {1: 2023, 2: 2025, 3: 2026}

# O CODIGO DO MODELO gravado na haste (RW4006, RW4012...) e a prova mais forte
# de geracao que um anuncio traz: o vendedor copia da etiqueta, nao da memoria.
# Medido no acervo (06/12/2026, 4.026 anuncios): cada codigo aparece com UMA
# geracao declarada ao lado (RW4012 com "gen 2" 173 vezes, RW4011 com "gen 3"
# 16, RW4006 com "gen 1" 62). Os poucos RW4006 com "gen 2" sao a descricao
# automatica do Wallapop chutando a geracao, e o codigo vence pela regra da
# mais barata. Codigo fora da tabela nao prova nada.
_GERACAO_POR_CODIGO = {
    "4006": 1, "4008": 1, "4009": 1, "4010": 1,   # wayfarer, wayfarer L, headliner, skyler
    "4012": 2, "4013": 2, "4014": 2,
    "4011": 3, "4015": 3, "4016": 3,              # 4016 e o aviator
}
_ARMACOES = ("wayfarer", "skyler", "headliner")
_LENTES = ("sol", "transitions", "graduada", "clara")

_PREFIXO = "rayban_meta"

# O que o painel mostra quando o anúncio É do produto e mesmo assim não virou
# chave. Em pt-BR e com acento porque é o dono quem lê.
_SEM_GERACAO = "geração não declarada"


def _texto(valor: str | None) -> str:
    """Grafia de anúncio -> texto comparável: sem acento, sem pontuação.

    Os anúncios são espanhóis e vêm com "2ª gen", "Ray-Ban" e traços da própria
    IA. A normalização NFKD é o que faz o ordinal "2ª" virar "2a" e casar a
    forma que o brief pede; sem ela, "2ª gen" não seria evidência de nada.
    """
    if not valor:
        return ""
    s = unicodedata.normalize("NFKD", str(valor).strip().lower())
    s = "".join(c for c in s if not unicodedata.combining(c))
    s = re.sub(r"[^a-z0-9]+", " ", s)
    return re.sub(r"\s+", " ", s).strip()


# A pontuação que TERMINA uma ideia. Vira uma barra, que não é espaço e por isso
# nenhum `\s*` atravessa. A lista é a do perfil do Watch, pela mesma experiência
# cara: só pontuação de FRASE, porque parêntese, colchete, barra e hífen separam
# DENTRO do nome do produto ("Ray-Ban Meta (2ª generación)"), e a quebra de
# linha e o marcador de lista entram porque metade das descrições do Wallapop é
# uma lista de itens sem pontuação nenhuma.
_PAUSA_RX = re.compile(r"[.,;:!?\n\r•*]+")
_PONTO_DE_ABREVIATURA_RX = re.compile(
    r"(\d)\.\s*(?=(?:a|o|ra|da|do|er)\s*gen)|(gen)\.\s*(?=\d)")


def _texto_pausado(valor: str | None) -> str:
    """Como `_texto`, mas a pontuação de frase vira uma PAUSA que não some.

    É sobre este texto que a evidência de geração é lida, e não sobre `_texto`:
    "Gafas Ray-Ban Meta última gen" + "2 pares disponibles" viram "gen 2" quando
    o limite entre título e descrição some, e um número que fala de outra coisa
    cunharia a geração que decide contra qual mediana o preço é medido.
    """
    if not valor:
        return ""
    s = unicodedata.normalize("NFKD", str(valor).strip().lower())
    s = "".join(c for c in s if not unicodedata.combining(c))
    # O ponto DENTRO da abreviatura nao termina frase: "1.ª generacion" e
    # "gen. 2" virariam "1 | a generacion" e "gen | 2", e a geracao sumiria.
    s = _PONTO_DE_ABREVIATURA_RX.sub(r"\1\2", s)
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


# --- Evidência de geração (a decisão central do perfil) ----------------------
# A evidência é a PALAVRA ("gen", "generación"), o sinal exclusivo (o vídeo 3K
# só existe na gen 2), o código do modelo ou o numeral logo depois do nome. O
# numeral nu era proibido pela lição do Watch (lá ele media um aparelho contra a
# mediana de outro); aqui o acervo mostrou o contrário, ver `_NUMERAL_NU_RX`.
# Forma ORDINAL, em qualquer geracao: "2a gen", "2ª generación", "1ra gen",
# "2da", "1th", "3er". O ordinal espanhol tem varias grafias e o vendedor usa
# todas; antes so "2a" valia, e "Ray-Ban Meta 1ra Generación" chegou a ser
# avisada como gen 2 pela leitura da IA.
_ORDINAL = r"(?:a|o|ra|da|do|er|ro|th|nd|rd|st)?"
_GEN_RX = re.compile(
    r"\bgen(?:eracion)?\s*([1-9])\b"
    rf"|\b([1-9]){_ORDINAL}\s*gen(?:eracion)?\b"
)
_GEN_POR_EXTENSO = {"primera": 1, "segunda": 2, "tercera": 3, "cuarta": 4}
_GEN_EXTENSO_RX = re.compile(r"\b(primera|segunda|tercera|cuarta)\s*generacion\b")
# O video 3K e exclusivo da gen 2: citar a resolucao e citar o produto.
_GEN2_SINAL_RX = re.compile(r"\b3k\b")
_CODIGO_RX = re.compile(r"\b(?:rw|rb)\s*(\d{4})(?!\d)")
# "G1", "G2": abreviatura que o vendedor usa no titulo. "G15" (a lente verde
# classica da Ray-Ban) nao casa, pelo limite de palavra.
_G_RX = re.compile(r"\bg([1-3])\b")
# O NUMERAL NU depois do nome ("Ray-Ban Meta 2", "Meta Wayfarer 1"). Medido no
# acervo (06/12/2026): em 33 anuncios com o numeral e uma geracao escrita ao
# lado, 31 batem e os 2 que divergem tambem nomeiam a gen 1 (a regra da mais
# barata decide). Sem ele, 69 anuncios de "Ray-Ban Meta 2" ficavam sem chave, e
# os de "Meta 1" com chave da gen 2 pela leitura da IA. O ruido depois do numeral
# ("2 pares", "2 unidades", "1 semana") continua barrado, e a troca ("cambio
# por rayban meta 2") nao fala do produto anunciado.
_NUMERAL_NU_RX = re.compile(
    r"\bmeta\s+(?:(?:ai|ia)\s+)?(?:(?:wayfarer|skyler|headliner)\s+)?([1-3])\b"
)
_TROCA_ANTES_RX = re.compile(r"\b(?:cambio|cambiar|cambiaria|intercambio)\s+(?:\w+\s+){0,3}$")

# O que, vindo logo DEPOIS da menção, prova que ela não era geração: é a unidade
# que separa um modelo de uma quantidade, de um preço ou de um prazo. "Última
# gen 2 unidades disponibles" tem "gen 2" dentro e não declara geração nenhuma.
#
# LISTA DO QUE NÃO PODE, e não do que pode, pela lição do Watch: o vendedor
# escreve prosa depois do modelo ("gen 2 impecables", "gen 2 con caja"), e
# enumerar o que PODE seguir recusaria justamente o anúncio normal.
#
# "lentes" e "cristales" ficam de FORA da lista de propósito: "gen 2 lentes
# graduadas" é anúncio legítimo, e barrá-lo perderia o produto para não ganhar
# nada.
_RUIDO_APOS_MENCAO = re.compile(
    r"^\s*(?:eur|euros?|pavos|gb|tb|dias?|semanas?|meses?|a[nñ]os?"
    r"|unidades?|uds?|piezas?|pares?|fotos?|km|cm|veces|vez|usos?|horas?|x)\b"
)


def _sem_ruido(texto: str, m: "re.Match[str]") -> bool:
    """A menção não é seguida de uma unidade que a desminta."""
    return not _RUIDO_APOS_MENCAO.match(texto[m.end():])


# A NEGAÇÃO da geração, atada à FRASE e a duas palavras de distância. "OJO: no
# son las gen 2" e "no es la gen 2, es la anterior" são como o vendedor honesto
# de uma gen 1 escreve, e lê-las como declaração de gen 2 mede o aparelho barato
# contra a mediana do caro: desconto aparente, alerta falso, o erro caro.
#
# As duas palavras são o compromisso, e o corte é apertado de propósito porque
# aqui os dois erros não custam o mesmo. Com janela larga, "no incluye estuche
# pero son gen 2" perderia a geração de um anúncio legítimo; com a janela curta,
# a negação só alcança o que está mesmo colado nela.
#
# A barra de `_texto_pausado` é o outro limite, e é ela que separa a negação de
# OUTRA ideia: "no dudes en preguntar, son las gen 2" tem a vírgula no meio, e
# uma negação da frase anterior não fala da geração.
_NEGACAO_DA_GERACAO_RX = re.compile(
    r"\b(?:no|ni|tampoco|jam[áa]s|nunca)\b(?:\s+\w+){0,2}\s*$"
)


def _negada(texto: str, m: "re.Match[str]") -> bool:
    """A menção vem logo depois de uma negação, na MESMA frase."""
    antes = texto[: m.start()].rsplit("|", 1)[-1]
    return bool(_NEGACAO_DA_GERACAO_RX.search(antes))


def _mencoes_de_geracao(
    texto: str, guarda_negacao: bool = True
) -> list[tuple[int, "re.Match[str]"]]:
    """(geração, casamento) de cada geração NOMEADA no texto, na ordem do texto.

    Fonte única das duas leituras que o perfil faz do texto: quais gerações o
    anúncio declara (`_geracoes_no_texto`) e ONDE ele as declara, que é o que a
    trava de recusa contraditória precisa para medir a distância até a negação.

    Sem teto de geração, ao contrário do Watch: lá a leitura partia de um
    numeral nu e um ruído qualquer cunhava um `watch_ultra_8` fantasma, que
    viraria preço de referência de si mesmo. Aqui a menção exige a palavra
    "gen"/"generación" escrita, e a Meta lança geração nova com frequência: pôr
    teto significaria o produto novo sair calado justamente no mês em que ele é
    o negócio.

    `guarda_negacao` só é desligada pela trava de recusa contraditória, e é o
    ponto todo dela: lá a frase É uma negação ("no existen las gen 2"), e
    aplicar a guarda apagaria justamente a menção que se quer encontrar.
    """
    achadas: list[tuple[int, "re.Match[str]"]] = []

    def vale(m: "re.Match[str]") -> bool:
        return _sem_ruido(texto, m) and not (guarda_negacao and _negada(texto, m))

    for m in _GEN_RX.finditer(texto):
        if vale(m):
            achadas.append((int(m.group(1) or m.group(2)), m))
    for m in _GEN_EXTENSO_RX.finditer(texto):
        if vale(m):
            achadas.append((_GEN_POR_EXTENSO[m.group(1)], m))
    achadas += [(2, m) for m in _GEN2_SINAL_RX.finditer(texto) if vale(m)]
    for m in _CODIGO_RX.finditer(texto):
        ger = _GERACAO_POR_CODIGO.get(m.group(1))
        if ger is not None:
            achadas.append((ger, m))
    achadas += [(int(m.group(1)), m) for m in _G_RX.finditer(texto) if vale(m)]
    for m in _NUMERAL_NU_RX.finditer(texto):
        antes = texto[: m.start()].rsplit("|", 1)[-1]
        if vale(m) and not _TROCA_ANTES_RX.search(antes):
            achadas.append((int(m.group(1)), m))
    return sorted(achadas, key=lambda par: par[1].start())


def _geracoes_no_texto(texto: str) -> set[int]:
    return {ger for ger, _m in _mencoes_de_geracao(texto)}


def _normalize(geracao=None) -> str | None:
    """Geração -> chave canônica, ou None quando não há chave.

    Devolver None tem DOIS significados aqui, e quem os separa é
    `_unknown_spec`:

    - geração 1 declarada: fora do corte por decisão comercial, silêncio (é o
      mesmo tratamento do iPhone 12);
    - geração nenhuma declarada: contado no painel como "geração não declarada",
      que é a decisão central deste perfil.

    Geração acima da conhecida é aceita por regra, como no iPad e no Watch: a
    Meta lança com frequência e o catálogo nasce aberto para cima.
    """
    ger = _to_int(geracao)
    if ger is None or ger < _GEN_MIN:
        return None
    return f"{_PREFIXO}_{ger}"


def _unknown_spec(data: dict) -> str | None:
    """O contador visível do painel, e a diferença deliberada para os irmãos.

    Três destinos para um anúncio que não vira chave:

    - gen 1 declarada: fora do corte, silêncio;
    - gen 2 ou maior declarada: vira chave, nada a avisar;
    - geração NENHUMA declarada: aqui.

    O terceiro caso é o que os outros perfis calam (lá, campo em branco é dado
    faltando e avisar afogaria o aviso do ADR 0018). Neste perfil ele é o
    número que o dono quer ver: é o tamanho do mercado que o bot está deixando
    passar por falta de uma palavra no anúncio.

    RECEBE O PAYLOAD EFETIVO (depois de `corroborate`), e é o contrato do hook
    em `base.py`. Com o bruto este contador erra dos DOIS lados, e os dois erros
    são justamente sobre a decisão central deste perfil:

    - a IA ALEGOU "gen 2" e o texto não confirma: no bruto a geração ainda está
      lá, o anúncio sai calado e o painel não conta o caso que a corroboração
      existe para pegar;
    - a IA OMITIU e o vendedor escreveu "gen 1": no bruto não há geração
      nenhuma, e o painel contaria como "não declarada" uma geração declarada
      (só que fora do corte, onde o certo é o silêncio).

    O efetivo sabe as duas coisas porque é o mesmo payload de que sai a chave:
    contar no painel o que não bate com a chave seria um número que não explica
    nada.
    """
    if _to_int(data.get("geracao")) is None:
        return _SEM_GERACAO
    return None


def _build_keys(data: dict):
    """data extraída -> (variant_key, fallback_key, specs assumidas).

    A armação só entra na chave fina COM eco, e a falta dela não é `assumed`: a
    maioria dos anúncios não diz a armação, e marcar suposição no caso comum
    encheria o painel de aviso sobre o normal do mercado.
    """
    model = _normalize(data.get("geracao"))
    if model is None:
        return None, None, []
    armacao = _texto(data.get("armacao"))
    if armacao in _ARMACOES:
        return f"{model}_{armacao}", model, []
    return model, model, []


# As duas formas de chave que este perfil produz, e SÓ elas. O rótulo é lido a
# partir de chave gravada no banco, que pode ser antiga ou de uma versão
# anterior do catálogo: casar a forma inteira (em vez de fatiar por posição) é o
# que impede uma chave estranha de virar exceção dentro da notificação, que é
# justamente onde o alerta se perderia sem ninguém ver.
_CHAVE_RX = re.compile(rf"^{_PREFIXO}_(\d+)(?:_({'|'.join(_ARMACOES)}))?$")


def _label(variant_key: str | None) -> str:
    """Rótulo humano da variante para as notificações."""
    m = _CHAVE_RX.match(variant_key or "")
    if m is None:
        return "Ray-Ban Meta nao identificado"
    ger, armacao = m.groups()
    nome = f"Ray-Ban Meta gen {ger}"
    return f"{nome} {armacao.title()}" if armacao else nome


# A IA de lote foi treinada antes de setembro de 2025 e recusa em BLOCO: no
# MacBook da OLX isso custou 388 anúncios e 24 lotes com 80-100% de recusa (ADR
# 0019). Listar o campo no schema não basta: o prompt AFIRMA que o produto
# existe.
_PROMPT_RULES = """\
- As Ray-Ban Meta gen 2 (setembro de 2025, video 3K) e gen 3 (2026) EXISTEM. A Meta \
lanca geracao nova com frequencia: gen 4 ou maior e REAL quando anunciada, preencha \
normalmente e NAO recuse. NUNCA registre em `inconsistencies` que a gen 2 ou a gen 3 \
nao existem.
- Os anuncios estao em ESPANHOL (Wallapop, Espanha).
- `is_target`: false para Ray-Ban comum (sem camera), Ray-Ban Stories (2021), \
Ray-Ban Display, Oakley Meta, oculos genericos com camera e fundas/estuches \
vendidos sozinhos.
- `geracao`: o numero, SOMENTE se o anuncio disser ("gen 2", "segunda generacion", \
"Ray-Ban Meta 2", "1ra gen"), citar o codigo do modelo (RW4006/RW4008/RW4009/RW4010 = 1, \
RW4012/RW4013/RW4014 = 2, RW4011/RW4015/RW4016 = 3) ou o video 3K (gen 2). NAO deduza \
pela data nem pelo preco: se o anuncio nao diz, OMITA o campo.
- `armacao`: "wayfarer", "skyler" ou "headliner", so com mencao explicita.
- `lente`: "sol", "transitions", "graduada" ou "clara", so com mencao explicita.
- SINAIS QUE DESVALORIZAM (em `defects`): lentes rayadas, bisagra floja, bateria \
degradada, no enciende/no conecta, mojado, sin estuche de carga, "solo caja", \
"solo cambio". REPLICA e praga nesta categoria: qualquer mencao a replica, copia, \
1:1, "tipo ray-ban" e `is_target` false.
- `positives`: factura, garantia, caja completa, estuche de carga, precintado, \
lentes extra.
- `defects`: copie com a palavra do vendedor se faltar o estojo de carga ("sin \
estuche", "solo las gafas"), se o estojo nao carrega, se a lente esta rayada ou rota, \
se a patilla/bisagra esta rota, se camara, audio, microfono ou bluetooth falham e se \
as lentes sao graduadas.
- Registre em `inconsistencies` divergencias entre titulo, descricao e campos."""

_EXTRA_FIELDS = {
    "geracao": {"type": "integer"},
    "armacao": {"type": "string", "enum": ["wayfarer", "skyler", "headliner", "unknown"]},
    "lente": {"type": "string", "enum": ["sol", "transitions", "graduada", "clara", "unknown"]},
}


# --- Corroboração textual (ADR 0008 da OLX) ----------------------------------
# A régua: a chave de variante (que decide COM QUEM o preço é comparado) só usa
# spec com evidência. O LLM inventa spec com convicção, e o campo estruturado do
# Wallapop é auto-preenchido e já mentiu chip na OLX (ADR 0022).

# O eco de cada armação: o token, escrito. Não há forma curta nem sinônimo
# comercial (ninguém escreve "wf" para wayfarer), então a lista é o catálogo.
_ECO_ARMACAO: dict[str, "re.Pattern[str]"] = {
    nome: re.compile(rf"\b{nome}\b") for nome in _ARMACOES
}

# O eco de cada lente. Vale para a flag informativa e para limpar a alegação da
# IA; nenhum deles entra na chave, então o custo de errar aqui é uma linha a
# mais ou a menos no texto do alerta, e não uma mediana errada.
#
# "clara" exige o substantivo ao lado ("lentes claras"), porque solta ela é
# adjetivo comum do espanhol; as outras três são específicas o bastante.
_ECO_LENTE: dict[str, "re.Pattern[str]"] = {
    "sol": re.compile(r"\bde\s*sol\b|\bsolares\b|\bpolarizad"),
    "transitions": re.compile(r"\btransitions?\b|\bfotocrom[áa]tic"),
    "graduada": re.compile(r"\bgraduad[ao]s?\b|\bcon\s*graduaci[óo]n\b"),
    "clara": re.compile(r"\b(?:lentes?|cristales?)\s*(?:clar[ao]s?|transparentes?)\b"),
}


def _corroborate(data: dict, strong: str, weak: str) -> tuple[dict, dict]:
    eff = dict(data)
    ev: dict = {}
    # Duas normalizações do MESMO texto, e a diferença entre elas é o que cada
    # leitura pode atravessar: a geração NÃO pode atravessar pontuação de frase
    # (ver `_texto_pausado`), e o eco da armação pode, porque "Ray-Ban Meta,
    # wayfarer" é um anúncio só.
    forte_pausado = _texto_pausado(strong)
    forte, fraco = _texto(strong), _texto(weak)
    tudo = forte + " " + fraco

    # A GERAÇÃO SOBREPÕE a alegação da IA, nos dois sentidos, e é lida SÓ do
    # texto do vendedor (título + descrição). Os atributos estruturados não
    # cunham geração nem quando dizem "gen 2": eles são auto-preenchidos, e esta
    # é a única spec que decide contra qual mediana o preço é medido.
    #
    # Mais de uma geração nomeada ("vendo la gen 2, cambio por la gen 3") não
    # prova nenhuma: fica a MAIS BARATA, que é o pior caso e a régua de todo
    # este repositório. Se o preço é bom no pior caso, é bom de verdade.
    gers = _geracoes_no_texto(forte_pausado)
    if gers:
        eff["geracao"] = min(gers)
        ev["model"] = ev["geracao"] = "text"
    else:
        # Sem prova, sem chave: `_build_keys` devolve None e `_unknown_spec`
        # conta o anúncio no painel. É a decisão central do perfil.
        eff["geracao"] = None
        ev["model"] = ev["geracao"] = "none"

    # A armação aceita eco também nos atributos estruturados: ela não decide a
    # linha do produto (isso é da geração), só refina a chave dentro dela, e
    # sem eco nenhum a chave fica na grossa, que é o estado normal.
    armacao = _texto(data.get("armacao"))
    if armacao in _ARMACOES:
        rx = _ECO_ARMACAO[armacao]
        if rx.search(forte):
            ev["armacao"] = "text"
        elif rx.search(fraco):
            ev["armacao"] = "props"
        else:
            eff["armacao"] = None   # _build_keys deixa a chave na grossa
            ev["armacao"] = "none"
    lente = _texto(data.get("lente"))
    if lente in _LENTES and not _ECO_LENTE[lente].search(tudo):
        eff["lente"] = None
        ev["lente"] = "none"
    return eff, ev


# --- Escopo comercial pelo título (espanhol) ---------------------------------
# Produto IRMÃO nomeado no título: nem vale a requisição do detalhe, que é o
# recurso escasso. "Ray-Ban Stories" é o produto de 2021 (sem assistente, outro
# preço), "Ray-Ban Display" e "Oakley Meta" são outros produtos da mesma Meta.
#
# Sem regra de "dentro" que salve o anúncio, ao contrário do Watch, e é
# deliberado: quem vende a gen 2 não escreve "stories" no título. A menção é
# sinal de que o anúncio é outro produto, ou de que o vendedor está empurrando
# o antigo com o nome do novo.
_TITULO_FORA_RX = re.compile(r"\bstories\b|\bdisplay\b|\boakley\b")


# Palavra do produto no titulo (sem acento, minusculo). "Gafas" sozinha nao
# entra: casaria com todo oculos de sol e a trava nao cortaria nada. Ver
# `palavra_do_produto` em base.py.
_PALAVRA_RX = re.compile(
    r"ray\s*-?\s*ban|\bmeta\b|wayfarer|skyler|headliner|smart\s*glasses"
)


def _out_of_scope(titulo: str | None) -> bool:
    """O título nomeia um produto irmão? Então nem vale a requisição.

    Olha só o TÍTULO, de propósito: os campos estruturados da plataforma são
    auto-preenchidos e já mentiram chip na OLX (ADR 0022), e pular um anúncio
    por causa deles seria perder um negócio sem nunca saber que ele existiu.
    """
    return bool(_TITULO_FORA_RX.search(_texto(titulo)))


# --- Recusa contraditória (ADR 0019 da OLX) ----------------------------------
# A negação aceita as DUAS línguas: o prompt é escrito em pt-BR e a IA pode
# responder nele, mas o anúncio é espanhol e "no existe" também aparece.
_NEGACAO_DE_MODELO_RX = re.compile(
    r"n[ãa]?o\s+existe|inexistente|n[ãa]?o\s+(?:foi\s+|fue\s+)?lan[çcz]ad"
)
# Distância máxima, em caracteres, entre a menção e a negação para que a negação
# seja SOBRE ela: sem isto, "el numero de serie no existe, y el vendedor dice
# que son las gen 2" (recusa correta) seria lida como negação da gen 2.
_PERTO = 40


def _denied_spec(data: dict) -> str | None:
    """A geração do catálogo que a IA recusou alegando não existir.

    Isto não é julgamento, é CONTRADIÇÃO: o catálogo é a fonte sobre o que a
    Meta vende, e a IA de lote foi treinada antes da gen 2. Sem esta trava, um
    lote inteiro de gen 2 morre recusado e nada acusa.

    Só vale da gen 2 para cima. "Estas gafas no son Ray-Ban Meta" está certo, e
    proteger isso transformaria a trava em defensora de réplica, que é praga
    nesta categoria.
    """
    if data.get("is_target"):
        return None
    for item in data.get("inconsistencies") or []:
        texto = _texto_pausado(str(item))
        neg = _NEGACAO_DE_MODELO_RX.search(texto)
        if not neg:
            continue
        # Sem a guarda de negação, e é o ponto: a frase inteira aqui É uma
        # negação, e a guarda apagaria a menção que se quer encontrar.
        for ger, m in _mencoes_de_geracao(texto, guarda_negacao=False):
            if ger < _GEN_MIN:
                continue
            if min(abs(m.start() - neg.end()), abs(neg.start() - m.end())) <= _PERTO:
                return f"{_PREFIXO}_{ger}"
    return None


# --- Sinais de desvalorização ------------------------------------------------
# Os padrões COMPARTILHADOS moram em `app/products/senales_es.py`: é o mesmo
# vendedor espanhol escrevendo sobre iPhone, iPad, Watch e estas gafas, e uma
# cópia por perfil garante o pior desfecho (alguém melhora a regex num arquivo e
# os outros ficam com a versão velha sem nada acusar).
_GRAVE_RX = senales_es.GRAVE_RX

# O subconjunto DESTE perfil, enumerado. Escrever `tuple(SINAIS)` seria mais
# curto e ERRADO: inverteria o contrato do módulo compartilhado, e a flag que
# uma tarefa futura escrever para outro produto entraria aqui sozinha, mudando o
# que este perfil pontua sem ninguém abrir este arquivo.
#
# Ficam de FORA, e é deliberado: `icloud_bloqueado` e `imei_bloqueado` (a conta
# é da Meta e não há SIM), `face_id_inoperante`, `pantalla_rota`,
# `pantalla_cambiada`, `trasera_rota` e `camara_o_audio` (não há tela, e a
# câmera destas gafas quando falha aparece como "no conecta", que já é grave).
_FLAGS = (
    "no_enciende",
    "piezas",
    "mojado",
    # Veio do perfil do Watch para a tabela compartilhada quando ESTE perfil
    # passou a precisar dela: a regra escrita lá é que o sinal MUDA de casa em
    # vez de ser copiado.
    "bateria_degradada",
    "precintado_o_garantia",
)

_text_flags_compartilhados = senales_es.construir_text_flags(_FLAGS)

# Os sinais que só existem NESTE produto, e por isso não moram na tabela
# compartilhada: nenhum outro perfil tem lente, bisagra ou estojo de carga.
#
# (flag, padrão, aplica_guarda_de_negação). A guarda NÃO se aplica quando o
# defeito É a negação: "sin estuche" quer dizer que ele não vem, e aplicá-la ali
# apagaria exatamente o sinal que se quer pegar.
#
# O ENCHIMENTO entre o substantivo e o defeito ("el cristal TIENE arañazos",
# "lentes CON arañazos"), com três palavras de folga, que é o que cobre o
# "están un poco rayadas" do anúncio real sem soltar o substantivo do defeito.
# A pontuação já é limite natural (`\w+\s+` não atravessa vírgula), então a
# folga não vaza para a frase seguinte. Ele NÃO pode atravessar uma negação, e é a
# parte que custa dinheiro: a guarda de negação de `senales_es` olha o que vem
# ANTES do casamento, então um enchimento que engolisse o "sin" de "lentes sin
# rayas ni arañazos" deixaria a guarda sem nada para ver, e o argumento de
# venda viraria defeito.
_ENCHIMENTO = r"(?:(?!\b(?:no|sin|ni|nunca|jam[áa]s|cero)\b)\w+\s+){0,3}"
# As formas do risco: "rayado/rayada/rayas", "raya" seca, "arañazo" (o
# substantivo, que é como o vendedor espanhol descreve) e "arañado".
_RISCO = r"ray(?:a|ad)|ara[ñn]az|ara[ñn]ad"
#
# O dia em que um segundo perfil precisar de um destes, ele MUDA para
# `senales_es` em vez de ser copiado, e há teste que avisa se o nome passar a
# existir nos dois lugares.
_SINAIS_RAYBAN: tuple[tuple[str, "re.Pattern[str]", bool], ...] = tuple(
    (nome, re.compile(padrao), guarda)
    for nome, padrao, guarda in (
        # A lente rayada nas DUAS ordens em que o anúncio espanhol a escreve, e
        # com enchimento entre o substantivo e o defeito nas duas, porque a
        # adjacência estrita perdia justamente as frases mais comuns: "el
        # cristal tiene arañazos", "lentes con arañazos", "cristal con arañazos
        # leves", "tiene una raya en la lente". Risco na lente que não desconta
        # nada é um par arranhado medido como par inteiro, ou seja, alerta
        # falso, que é o erro caro deste sistema.
        #
        # DESVIO do brief, e o único: lá o padrão é `ar[añn]ad`, que não casa
        # palavra nenhuma do espanhol ("arañado" tem um "a" entre o "ar" e o
        # "ñ"). Escrito como está no brief, o ramo do arranhão nunca dispararia,
        # e sinal que nunca dispara é desconto que nunca acontece, em silêncio,
        # para sempre. Daí `ara[ñn]ad`, mais o substantivo ("arañazos") e a
        # "raya" seca, que é como se descreve um risco só.
        #
        # A flag entra uma vez só (ver `_text_flags`), então o anúncio que
        # escreve das duas formas não desconta em dobro.
        ("lente_rayada",
         rf"(lente|cristal)e?s?\s*{_ENCHIMENTO}({_RISCO})", True),
        ("lente_rayada",
         rf"({_RISCO})[oa]?s?\s+{_ENCHIMENTO}(lente|cristal)", True),
        ("bisagra_floja", r"bisagra\s*(floj|rot|suelt)", True),
        # O estojo É o carregador destas gafas: faltar não é acessório a menos,
        # é o aparelho sem como carregar. Desde 12/2026 é também trava do
        # portão (`veto_de_oculos`): 8 avisos do acervo eram óculos sem estojo.
        # "sin funda" vale porque "funda" é como metade dos vendedores chama o
        # estojo de carga ("funda cargadora"); "cargador" sozinho NÃO vale, é o
        # carregador de tomada que a Ray-Ban nunca incluiu ("no incluye
        # cargador, pero se cargan con cualquier cargador").
        ("sin_estuche",
         r"\bsin\s+(?:el\s+|la\s+|su\s+)?(?:estuche|funda)"
         r"|\bno\s+(?:incluye|tiene|trae|lleva|viene\s+con)\s+(?:el\s+|la\s+|su\s+)?"
         r"(?:estuche|funda)"
         r"|\bperd[ií]\s+(?:el\s+|la\s+)?(?:estuche|funda)", False),
        # Lente partida, ou o par vendido sem lente nenhuma ("sin cristales ya
        # que usaba los mios graduados").
        ("lente_rota",
         rf"(lente|cristal)e?s?\s*{_ENCHIMENTO}(rot[oa]s?\b|partid|rajad|agrietad|quebrad)",
         True),
        ("lente_rota",
         r"\b(?:sin|no\s+lleva(?:n)?)\s+(?:los\s+)?(?:cristales|lentes)\b"
         r"(?!\s+(?:rayad|ara[ñn]|graduad|de\s+repuesto|extra))", False),
        # A haste (patilla, varilla) partida. A dobradiça frouxa continua só
        # desconto (`bisagra_floja`); partida vira trava.
        ("patilla_rota",
         rf"(patilla|varilla|bisagra)s?\s*{_ENCHIMENTO}(rot[oa]s?\b|partid|rajad|despegad)",
         True),
        # A parte inteligente com defeito: câmera, áudio, microfone, conexão.
        # É o que diferencia estes óculos de um Ray-Ban comum de 100 EUR.
        ("falla_funcion",
         r"(c[áa]mara|altavo\w*|audio|sonido|micr[óo]\w*|bluetooth|bot[óo]n|t[áa]ctil"
         r"|bater[íi]a|funciones\s+inteligentes)s?\s+(?:\w+\s+){0,2}"
         r"(?:no\s+(?:funcion|va\b|se\s+oye|conecta|graba|responde)|falla|estropead"
         r"|da\s+problemas)", True),
        # O par inteiro parado: "no funcionan", "no cargan!!!", "no encienden".
        # "algo que no funciona" e "si no funciona" são o vendedor falando em
        # tese ("asegurarme de que no vendo algo que no funciona"), não defeito.
        ("no_funciona",
         r"(?<!que )(?<!si )\bno\s+(?:se\s+)?(?:funcionan?|cargan?|encienden?|conectan?)\b",
         False),
    )
)

# Lente GRADUADA instalada (do dono anterior): o par só revende depois de
# trocar a lente. Regra do dono (06/12/2026): cala só quando a lente ORIGINAL
# não vem junto. "Graduada" que fala da armação ("apta para lentes graduadas",
# "admite", "preparadas para graduación") não é lente instalada.
_GRADUADA_RX = re.compile(r"graduad[oa]s?\b|graduaci[óo]n\b")
_GRADUADA_NAO_E_LENTE_RX = re.compile(
    r"(?:apt[oa]s?|admite|compatibles?|preparad[oa]s?|optimizad[oa]s?|permite|pueden?"
    r"|poder\s+ser|para\s+(?:poder\s+)?(?:ponerl[oa]s|ser)|cambiar\s+los\s+cristales"
    r"|necesito|uso|llevo|mis|m[íi]os|tipos|compr)"
    r"[^.\n|]{0,40}$")
_GRADUADA_NEGADA_RX = re.compile(
    r"(?:\bno\b|\bsin\b|\bni\b)[\W_]*(?:\w+[\W_]+){0,2}$")
# A lente original junto: "conservo los originales", "cristales de sol a
# estrenar", "tengo los originales de sol", "de regalo".
_ORIGINAL_JUNTO_RX = re.compile(
    r"original(?:es)?\b|conserv|a\s+estrenar|sin\s+estrenar|de\s+regalo|incluy|repuesto"
    r"|se\s+puede\s+cambiar|tambi[ée]n\s+(?:los|las)\s+(?:cristales|lentes)")


def _graduada_sem_original(texto: str) -> bool:
    """Lente graduada instalada e nenhuma lente original junto."""
    instalada = False
    for m in _GRADUADA_RX.finditer(texto):
        antes = texto[max(0, m.start() - 60):m.start()]
        antes = re.split(r"[.\n!?;]", antes)[-1]
        if _GRADUADA_NAO_E_LENTE_RX.search(antes) or _GRADUADA_NEGADA_RX.search(antes):
            continue
        instalada = True
        break
    if not instalada:
        return False
    # "originales" que fala da caixa ou do estojo nao e lente: so vale perto de
    # cristal/lente.
    for m in _ORIGINAL_JUNTO_RX.finditer(texto):
        perto = texto[max(0, m.start() - 50):m.end() + 50]
        if re.search(r"cristal|lente", perto):
            return False
    return True


# A guarda de negação DESTES sinais, mais larga que a de `senales_es`: desde que
# a lente riscada virou trava (12/2026), "no tienen ningún golpe ni rayada en las
# lentes" deixou de ser só desconto e passaria a calar um anúncio bom. Ela olha
# só a FRASE do sinal (vírgula também separa), para a negação de outra coisa
# ("sin golpes, una raya en la lente") não apagar o defeito.
_NEGACAO_LOCAL_RX = re.compile(r"\b(?:no|nunca|sin|jam[áa]s|cero|ni|ning[uú]n[oa]?|nada)\b")
_JANELA_LOCAL = 30


def _afirmado(rx: "re.Pattern[str]", texto: str, guarda: bool) -> bool:
    for m in rx.finditer(texto):
        if not guarda:
            return True
        antes = re.split(r"[.,;:!?\n]", texto[max(0, m.start() - _JANELA_LOCAL):m.start()])[-1]
        if not _NEGACAO_LOCAL_RX.search(antes):
            return True
    return False


def _text_flags(texto: str) -> list[str]:
    """Sinais lidos direto do TEXTO do vendedor, das três procedências.

    Roda sobre título mais descrição COMPLETA, e é aí que ela ganha do prompt: a
    IA só enxerga os primeiros 700 caracteres, e o "ojo: sin estuche" costuma
    estar depois disso. Sendo código puro, roda de novo em cada rescore de graça
    (ADR 0001 da OLX).

    A terceira procedência é a LENTE: ela não entra na chave (fatiaria a mediana
    em doze células num mercado pequeno demais), então vira flag informativa de
    peso 0, que conta a história no alerta sem mexer na régua.
    """
    t = (texto or "").lower()
    flags = _text_flags_compartilhados(t)
    for nome, rx, guarda in _SINAIS_RAYBAN:
        # O `not in` não é enfeite: a mesma flag pode ganhar um segundo padrão
        # depois, e sem ele o peso seria descontado em dobro.
        if nome not in flags and _afirmado(rx, t, guarda):
            flags.append(nome)
    if _graduada_sem_original(t):
        flags.append("graduada_sin_original")
    for tipo in _LENTES:
        if _ECO_LENTE[tipo].search(t):
            flags.append(f"lente_{tipo}")
    return flags


# --- Trava do portão ----------------------------------------------------------
# O que NUNCA vira aviso, por barato que seja (regra do dono, 06/12/2026): o
# óculos tem de chegar ao Brasil pronto para revender. Cada flag daqui foi
# medida no acervo de 4.026 anúncios contra falso positivo (ver o PR).
# A conta Meta vinculada ficou de fora: no acervo inteiro ela só aparece como
# argumento de venda ("desvinculadas de mi cuenta").
VETOS: dict[str, str] = {
    "sin_estuche": "sem estojo de carga",
    "lente_rayada": "lente riscada",
    "lente_rota": "lente quebrada ou ausente",
    "patilla_rota": "haste quebrada",
    "falla_funcion": "camera, audio ou conexao com defeito",
    "no_funciona": "nao funciona, nao carga ou nao liga",
    "graduada_sin_original": "lente graduada sem a original",
}


def veto_de_oculos(titulo: str | None, descricao: str | None,
                   *defeitos: str) -> str | None:
    """Por que este Ray-Ban Meta não interessa, ou None.

    Lê título, descrição INTEIRA e os `defects` que a IA copiou do anúncio. Os
    defeitos da IA só valem para as flags de trava, e não para a graduada: lá a
    regra precisa do texto inteiro para achar a lente original junto.
    """
    texto = texto_forte(titulo, descricao).lower()
    flags = set(_text_flags(texto))
    for d in defeitos:
        flags |= set(_text_flags(str(d).lower())) - {"graduada_sin_original"}
    for flag, motivo in VETOS.items():
        if flag in flags:
            return motivo
    return None


# Pesos em pontos do score (0-100), do brief. As flags GRAVES não aparecem aqui
# de propósito: elas zeram pela condição, e somar peso seria descontar duas
# vezes a mesma coisa. As `lente_{tipo}` também não: são informativas, e o
# mercado não paga nem cobra por elas de forma estável.
_PESOS: dict[str, int] = {
    "lente_rayada": -8,
    "bisagra_floja": -6,
    "bateria_degradada": -6,
    "sin_estuche": -3,
    "precintado_o_garantia": 3,
}


def _score_penalty(ext: dict) -> float:
    """Soma dos sinais. Sem saúde de bateria numérica: o anúncio destas gafas
    nunca a cita, e o campo viraria o `battery_cycles` que base.py registra
    (extraído, gravado e nunca consultado)."""
    return float(sum(_PESOS.get(f, 0) for f in ext.get("flags") or []))


PROFILE = ProductProfile(
    key="rayban",
    display_name="Ray-Ban Meta",
    # O plural é DECLARADO: nome comercial não se pluraliza, e o painel colaria
    # um "s" produzindo "Ray-Ban Metas".
    display_name_plural="Ray-Ban Meta",
    noun="Ray-Ban Meta",
    prompt_rules=_PROMPT_RULES,
    extra_fields=_EXTRA_FIELDS,
    build_keys=_build_keys,
    unknown_spec=_unknown_spec,  # o contador de "geração não declarada"
    denied_spec=_denied_spec,    # sem isto a recusa em bloco mata o lote (ADR 0019)
    grave_defect_rx=_GRAVE_RX,
    text_flags=_text_flags,
    score_penalty=_score_penalty,
    out_of_scope=_out_of_scope,
    palavra_do_produto=_PALAVRA_RX,
    label=_label,
    corroborate=_corroborate,
    spec_props=("brand", "model", "condition"),
    # Decisão 3 da spec: 80 EUR. O piso padrão (100) foi calibrado com iPhone e
    # MacBook e aqui apagaria comparável legítimo (uma gen 2 com lente rayada
    # sai abaixo disso). O piso existe contra preço SIMBÓLICO, o "escríbeme",
    # não contra produto barato.
    ref_price_floor_eur=80,
    example_url=(
        "https://es.wallapop.com/search?keywords=ray-ban%20meta&min_sale_price=100"
    ),
)

register(PROFILE)
