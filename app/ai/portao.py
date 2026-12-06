"""O portao de alerta: "este anuncio interessa a ESTA busca?"

FONTE UNICA da pergunta. Mora num modulo proprio, e nao dentro de
`app/ai/analyze.py`, para a regra ter um arquivo e um teste.

Este modulo e PURO: nao recebe `Session`, nao consulta banco e so importa
`app.preferencias`, `app.tela` e `app.lixo`, que tambem sao puros. E isso que o
torna testavel sem banco e incapaz de virar ciclo.
"""
from __future__ import annotations

import json
from fnmatch import fnmatchcase

from app.aparelho import (PERFIS_APPLE, bloqueio, titulo_contradiz_modelo,
                           vidro_trincado)
from app.lixo import motivo_de_lixo
from app.preferencias import avaliar
from app.tela import PERFIS_COM_TELA, problema_de_tela

# Motivos, como constantes e nao literais soltos: o simulador do portao de
# confianca (`app/simulacao.py`) agrupa por eles, e literal solto vira erro de
# digitacao que nao aparece em teste nenhum.
MOTIVO_FORA_DA_VARIANTE = "variante fora da lista da busca"
MOTIVO_SUCATA = "sucata: score 0"
MOTIVO_SEM_PRECO = "anuncio sem preco utilizavel"
MOTIVO_TELA = "tela trincada, com defeito ou trocada"
MOTIVO_LIXO = "pecas, conserto, so foto ou procura"
MOTIVO_VIDRO = "vidro trincado (iPhone, qualquer lado)"
MOTIVO_BLOQUEIO = "iCloud, operadora, IMEI ou MDM bloqueado"
MOTIVO_ABAIXO_DO_PISO = "preco simbolico: abaixo de 10% do teto"
MOTIVO_SEM_DADOS = "sem busca, anuncio ou analise"
MOTIVO_DESCARTADO = "descartado pelas regras da busca"
MOTIVO_SEM_TETO_ACIMA = "sem teto: score no limiar ou acima"
MOTIVO_SEM_TETO_ABAIXO = "sem teto: score abaixo do limiar"
MOTIVO_ABAIXO_DO_TETO = "preco abaixo do teto"
MOTIVO_BANDA_OK = "na banda de negociacao, score confirmou"
MOTIVO_BANDA_NAO = "na banda de negociacao, score nao confirmou"
MOTIVO_ACIMA_DA_BANDA = "preco acima do teto mais a margem"


# Fracao do teto abaixo da qual o preco e simbolico ("1 EUR, escreva-me").
PISO_DO_TETO = 0.10


def _defeitos_extraidos(analysis) -> list[str]:
    """Os `defects` que a IA copiou do anuncio, com a palavra do vendedor."""
    try:
        defeitos = json.loads(analysis.extracted or "{}").get("defects")
    except (AttributeError, TypeError, ValueError):
        return []
    if not isinstance(defeitos, list):
        return []
    return [d for d in defeitos if isinstance(d, str)]


def padroes_de_variante(texto: str | None) -> tuple[list[str], list[str]]:
    """Texto do formulario -> (positivos, negativos), tudo em minusculas.

    Separador e virgula OU quebra de linha, porque o dono digita dos dois
    jeitos e nao ha razao para o formulario ser exigente. Padrao iniciado por
    `!` e NEGATIVO.
    """
    positivos: list[str] = []
    negativos: list[str] = []
    for pedaco in (texto or "").replace("\n", ",").split(","):
        p = pedaco.strip().lower()
        if not p:
            continue
        if p.startswith("!"):
            resto = p[1:].strip()
            if resto:
                negativos.append(resto)
        else:
            positivos.append(p)
    return positivos, negativos


def casa_variante(texto: str | None, variant_key, fallback_key) -> bool:
    """A variante deste anuncio casa a lista desta busca?

    Lista vazia passa tudo: e o comportamento de hoje, e e o que mantem as
    buscas sensor e qualquer busca futura de exploracao funcionando sem
    configuracao nenhuma.

    A chave testada e `variant_key` e, quando ela e nula, `fallback_key`.
    Exigir so a fina calaria para sempre todo produto cuja configuracao quase
    nunca e declarada (Ray-Ban Meta, Apple Watch, PS5) — a mesma razao pela
    qual `score_analysis` so desiste quando AS DUAS sao nulas.

    Anuncio sem NENHUMA das duas chaves, com lista preenchida, CALA: a lista e
    a pergunta "e o produto que eu quero?", e um anuncio que o catalogo nao
    identificou nao sabe responde-la. Sem lista, ele continua passando.

    `*` e curinga em QUALQUER posicao (fnmatch), e nao so no sufixo: o pedido
    do PS5 (`!*digital*`) precisa casar no meio.
    """
    positivos, negativos = padroes_de_variante(texto)
    if not positivos and not negativos:
        return True
    chave = variant_key if variant_key is not None else fallback_key
    if not chave:
        return False
    chave = str(chave).lower()
    # Negativo vence os positivos, SEMPRE. E o que permite dizer "toda a
    # familia, menos estas duas configuracoes" sem enumerar a familia.
    if any(fnmatchcase(chave, n) for n in negativos):
        return False
    if not positivos:
        return True  # lista so de exclusoes: aceita todo o resto
    return any(fnmatchcase(chave, p) for p in positivos)


def explica_alvo(search, listing, analysis) -> tuple[bool, str]:
    """(vai alertar?, por que) — decisao e explicacao no MESMO lugar.

    `no_alvo` delega aqui de proposito. O simulador do portao de confianca
    precisa dizer por qual passo cada anuncio passou, e uma segunda funcao que
    reconstruisse o motivo seria uma segunda copia da regra: exatamente o
    defeito que este modulo existe para matar.
    """
    if search is None or listing is None or analysis is None:
        return False, MOTIVO_SEM_DADOS

    # 0. As regras do dono (`Search.regras`). O veto vem antes de tudo: abaixo
    #    do teto o preco decide sozinho, entao so aqui um descarte vale.
    regras = avaliar(search, listing, analysis)
    if regras is not None and regras.vetos:
        return False, MOTIVO_DESCARTADO

    # Tela da frente com problema ou trocada nao interessa a busca nenhuma de
    # aparelho com tela, por barato que seja (`app/tela.py`).
    perfil = analysis.profile_key or search.profile_key
    if perfil in PERFIS_COM_TELA and problema_de_tela(
            listing.title, listing.description,
            *_defeitos_extraidos(analysis)):
        return False, MOTIVO_TELA

    # iPhone: vidro trincado de qualquer lado cala (regra do dono, 06/12/2026).
    defeitos = _defeitos_extraidos(analysis)
    if perfil == "iphone" and vidro_trincado(
            listing.title, listing.description, *defeitos):
        return False, MOTIVO_VIDRO

    # Aparelho Apple preso a conta, operadora ou empresa nao e compravel.
    if perfil in PERFIS_APPLE and bloqueio(
            listing.title, listing.description, *defeitos):
        return False, MOTIVO_BLOQUEIO

    # Venda para pecas ou conserto, so a foto, ou alguem querendo comprar
    # (`app/lixo.py`). Mesmo motivo da tela: o preco baixo nao salva.
    if motivo_de_lixo(listing.title, listing.description):
        return False, MOTIVO_LIXO

    # 1. E o produto que eu quero?
    if not casa_variante(search.variantes_permitidas,
                         analysis.variant_key, analysis.fallback_key):
        return False, MOTIVO_FORA_DA_VARIANTE

    #    No iPhone o modelo do TITULO vence a leitura da IA, que as vezes le
    #    "iPhone 14 Pro Max" como 15 Pro Max (81 casos no acervo, 06/12/2026).
    #    So vale com lista: sem lista, qualquer modelo interessa.
    if (perfil == "iphone"
            and padroes_de_variante(search.variantes_permitidas)[0]
            and titulo_contradiz_modelo(
                listing.title, analysis.variant_key or analysis.fallback_key)):
        return False, MOTIVO_FORA_DA_VARIANTE

    # 2. Sucata cala SEMPRE, e ela nao depende de mediana: em
    #    `compute_pre_score`, "pecas"/"defeito grave" zera a nota ANTES de
    #    consultar a referencia, de proposito. Entao `score == 0` e veredito
    #    sobre o APARELHO e `score is None` e "nao sei o preco de mercado".
    #    Sao coisas diferentes e o portao trata as duas diferente.
    if analysis.score == 0:
        return False, MOTIVO_SUCATA

    # Preco ausente ou zero nao e pechincha, e dado ruim — e sem preco nao ha
    # teto que decida. (`compute_pre_score` ja devolve score None nesse caso,
    # entao antes desta spec o anuncio ja calava; aqui a decisao vira
    # explicita, para o teto nao passar a aprova-lo por engano.)
    if not listing.price or listing.price <= 0:
        return False, MOTIVO_SEM_PRECO

    # Com teto, preco muito abaixo dele nao e pechincha: e anuncio de 1 EUR.
    if (search.teto_eur is not None
            and listing.price < search.teto_eur * PISO_DO_TETO):
        return False, MOTIVO_ABAIXO_DO_PISO

    nota = analysis.score if regras is None else regras.nota(analysis.score)
    limiar_ok = nota is not None and nota >= search.min_score

    # 3. Sem teto: exatamente o portao de hoje. NULL nao e zero.
    if search.teto_eur is None:
        return ((True, MOTIVO_SEM_TETO_ACIMA) if limiar_ok
                else (False, MOTIVO_SEM_TETO_ABAIXO))

    # 4. Abaixo do teto o preco decide sozinho. E este passo que faz o alvo
    #    NOVO funcionar no dia 1, sem esperar os 5 comparaveis da mediana.
    if listing.price <= search.teto_eur:
        return True, MOTIVO_ABAIXO_DO_TETO

    # 5. Banda de negociacao: o dono negocia, entao um pouco acima do teto
    #    ainda interessa — desde que o anuncio esteja MESMO barato.
    #
    #    "Barato" aqui e estar abaixo da mediana, e nao ter nota alta. A nota
    #    vem de uma curva em SINO: ela sobe ate ~28% de desconto e DESCE depois,
    #    porque desconto grande demais e sinal de golpe. Enquanto a banda pedia
    #    `score >= min_score`, ela portanto rejeitava o anuncio mais barato dela
    #    — o oposto do que a propria regra queria dizer. Medido no alvo do Apple
    #    Watch Series 10 (teto 150, margem 25%, mediana ~300):
    #
    #        187 EUR (38% off) -> nota 53   |  155 EUR (48% off) -> nota 27
    #
    #    ou seja, quanto melhor o negocio, mais calado o bot ficava.
    #
    #    A condicao virou OU, e nunca E: quem passa pela nota hoje continua
    #    passando. So somamos quem esta abaixo da mediana e a curva punia por
    #    estar barato demais. Alertar a mais custa 5 segundos de leitura;
    #    alertar a menos e perda invisivel e irreversivel.
    margem = search.margem_pct if search.margem_pct is not None else 0
    if listing.price <= search.teto_eur * (1 + margem / 100):
        abaixo_da_mediana = (analysis.discount_pct is not None
                             and analysis.discount_pct > 0)
        return ((True, MOTIVO_BANDA_OK) if (limiar_ok or abaixo_da_mediana)
                else (False, MOTIVO_BANDA_NAO))

    return False, MOTIVO_ACIMA_DA_BANDA


def no_alvo(search, listing, analysis) -> bool:
    """O portao propriamente dito. Ver `explica_alvo` para o porque de cada
    passo — esta funcao existe so para quem nao precisa do motivo."""
    return explica_alvo(search, listing, analysis)[0]
