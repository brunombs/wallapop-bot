"""O portao de alerta: "este anuncio interessa a ESTA busca?"

FONTE UNICA da pergunta. Mora num modulo proprio, e nao dentro de
`app/ai/analyze.py`, para a regra ter um arquivo e um teste.

Este modulo e PURO: nao recebe `Session`, nao consulta banco e so importa
`app.preferencias`, `app.tela`, `app.lixo` e o perfil `app.products.rayban`,
que tambem sao puros. E isso que o
torna testavel sem banco e incapaz de virar ciclo.
"""
from __future__ import annotations

import json
from fnmatch import fnmatchcase

from app.aparelho import (PERFIS_APPLE, bloqueio, camera_ou_face_id,
                           titulo_contradiz_modelo, vidro_sem_lado,
                           vidro_trincado)
from app.lixo import motivo_de_lixo
from app.preferencias import avaliar
from app.teclado import falha_de_teclado
from app.products.rayban import veto_de_oculos
from app.tela import PERFIS_COM_TELA, problema_de_tela

# Motivos, como constantes e nao literais soltos: o simulador do portao de
# confianca (`app/simulacao.py`) agrupa por eles, e literal solto vira erro de
# digitacao que nao aparece em teste nenhum.
MOTIVO_FORA_DA_VARIANTE = "variante fora da lista da busca"
MOTIVO_SUCATA = "sucata: score 0"
MOTIVO_SEM_PRECO = "anuncio sem preco utilizavel"
MOTIVO_TELA = "tela trincada, com defeito ou trocada"
MOTIVO_LIXO = "pecas, conserto, so foto ou procura"
MOTIVO_VIDRO = "vidro trincado sem dizer o lado (iPhone)"
MOTIVO_CAMERA = "Face ID ou camera com defeito (iPhone)"
MOTIVO_TRASEIRA_ABAIXO = "traseira trincada, abaixo do teto reduzido"
MOTIVO_TRASEIRA_BANDA = "traseira trincada, na banda reduzida"
MOTIVO_TRASEIRA_ACIMA = "traseira trincada, acima do teto reduzido"
MOTIVO_GOLPE = "preco de golpe: menos da metade da mediana (iPhone caro)"
MOTIVO_BLOQUEIO = "iCloud, operadora, IMEI ou MDM bloqueado"
MOTIVO_TECLADO = "MacBook com teclado, trackpad ou Touch ID com falha"
MOTIVO_OCULOS = "Ray-Ban Meta sem estojo, com lente, haste ou funcao com defeito"
MOTIVO_ABAIXO_DO_PISO = "preco simbolico: abaixo de 10% do teto"
MOTIVO_SEM_DADOS = "sem busca, anuncio ou analise"
MOTIVO_DESCARTADO = "descartado pelas regras da busca"
MOTIVO_SEM_TETO_ACIMA = "sem teto: score no limiar ou acima"
MOTIVO_SEM_TETO_ABAIXO = "sem teto: score abaixo do limiar"
MOTIVO_ABAIXO_DO_TETO = "preco abaixo do teto"
MOTIVO_BANDA_OK = "na banda de negociacao, score confirmou"
MOTIVO_BANDA_NAO = "na banda de negociacao, score nao confirmou"
MOTIVO_BANDA_SEM_NOTA = "na banda de negociacao, sem mediana para dar nota"
MOTIVO_ACIMA_DA_BANDA = "preco acima do teto mais a margem"


# Fracao do teto abaixo da qual o preco e simbolico ("1 EUR, escreva-me").
PISO_DO_TETO = 0.10

# iPhone com a traseira trincada (regra do dono, 06/12/2026 tarde): ainda
# interessa, pagando menos. "Pago 550 num perfeito; com a traseira trincada,
# 500." O teto cai 10% e a margem de negociacao cai pela metade.
DESCONTO_TRASEIRA = 0.10

# Golpe (pedido do dono, 06/12/2026 tarde: "seria bom nao receber golpe").
# iPhone com mediana de 400 EUR ou mais anunciado a 45% ou mais abaixo dela.
# Medido no acervo: dos 194 anuncios assim que passavam o resto do portao,
# a amostra de 45 era golpe ou defeito escondido ("17 Pro Max" a 250 EUR,
# "14 Pro Max na carcaca do 17", 1 EUR). Em iPhone barato a mediana e baixa
# e a regra nao vale: 120 EUR num 13 mini pode ser so pressa.
GOLPE_DESCONTO = 0.45
GOLPE_MEDIANA_MINIMA = 400


def traseira_trincada(search, listing, analysis) -> str | None:
    """O trecho da traseira trincada, se este anuncio de iPhone declara uma."""
    if listing is None or analysis is None:
        return None
    perfil = analysis.profile_key or getattr(search, "profile_key", None)
    if perfil != "iphone":
        return None
    return vidro_trincado(listing.title, listing.description,
                          *_defeitos_extraidos(analysis))


def teto_e_margem(search, listing, analysis) -> tuple[float | None, float]:
    """(teto, margem %) que valem para ESTE anuncio: com a traseira trincada,
    os da busca com o desconto de `DESCONTO_TRASEIRA`."""
    teto = search.teto_eur
    margem = search.margem_pct if search.margem_pct is not None else 0
    if teto is not None and traseira_trincada(search, listing, analysis):
        return teto * (1 - DESCONTO_TRASEIRA), margem / 2
    return teto, margem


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

    # iPhone: vidro trincado sem dizer o lado pode ser a tela, e cala. A
    # traseira declarada nao cala: baixa o teto (`teto_e_margem`). Sem teto
    # nao ha o que baixar, e ela cala como antes.
    defeitos = _defeitos_extraidos(analysis)
    traseira = traseira_trincada(search, listing, analysis)
    if perfil == "iphone" and (
            vidro_sem_lado(listing.title, listing.description, *defeitos)
            or (traseira and search.teto_eur is None)):
        return False, MOTIVO_VIDRO

    # iPhone: Face ID ou camera com defeito nunca (regra do dono, 06/12/2026).
    if perfil == "iphone" and camera_ou_face_id(
            listing.title, listing.description, *defeitos):
        return False, MOTIVO_CAMERA

    # Aparelho Apple preso a conta, operadora ou empresa nao e compravel.
    if perfil in PERFIS_APPLE and bloqueio(
            listing.title, listing.description, *defeitos):
        return False, MOTIVO_BLOQUEIO

    # MacBook: teclado, trackpad e Touch ID vem presos ao chassi ou a placa,
    # e a falha nao tem conserto barato (regra do dono, 06/12/2026).
    if perfil == "macbook" and falha_de_teclado(
            listing.title, listing.description, *defeitos):
        return False, MOTIVO_TECLADO

    # Ray-Ban Meta que nao chega ao Brasil pronto para revender: sem estojo de
    # carga, lente riscada, quebrada ou graduada sem a original, haste
    # quebrada, camera ou audio com defeito (`app/products/rayban.py`).
    if perfil == "rayban" and veto_de_oculos(
            listing.title, listing.description, *defeitos):
        return False, MOTIVO_OCULOS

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

    # Golpe: a traseira trincada declarada explica o preco e fica de fora.
    if (perfil == "iphone" and not traseira
            and analysis.ref_price is not None
            and analysis.ref_price >= GOLPE_MEDIANA_MINIMA
            and analysis.discount_pct is not None
            and analysis.discount_pct >= GOLPE_DESCONTO):
        return False, MOTIVO_GOLPE

    nota = analysis.score if regras is None else regras.nota(analysis.score)
    limiar_ok = nota is not None and nota >= search.min_score

    # 3. Sem teto: exatamente o portao de hoje. NULL nao e zero.
    if search.teto_eur is None:
        return ((True, MOTIVO_SEM_TETO_ACIMA) if limiar_ok
                else (False, MOTIVO_SEM_TETO_ABAIXO))

    teto, margem = teto_e_margem(search, listing, analysis)

    # 4. Abaixo do teto o preco decide sozinho. E este passo que faz o alvo
    #    NOVO funcionar no dia 1, sem esperar os 5 comparaveis da mediana.
    if listing.price <= teto:
        return True, (MOTIVO_TRASEIRA_ABAIXO if traseira
                      else MOTIVO_ABAIXO_DO_TETO)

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
    if listing.price <= teto * (1 + margem / 100):
        abaixo_da_mediana = (analysis.discount_pct is not None
                             and analysis.discount_pct > 0)
        # Sem mediana nao ha nota nem desconto, e o anuncio CHEGA com "sem
        # nota" (regra do dono, 07/12/2026: Watch Ultra 1 a 230 EUR com teto
        # 200 calava, e "dava para pedir os 200"). Calar o que o bot nao sabe
        # avaliar e perda invisivel; o dono avalia sozinho.
        sem_mediana = (analysis.score is None
                       and analysis.discount_pct is None)
        if sem_mediana and not traseira:
            return True, MOTIVO_BANDA_SEM_NOTA
        if not (limiar_ok or abaixo_da_mediana):
            return False, MOTIVO_BANDA_NAO
        return True, MOTIVO_TRASEIRA_BANDA if traseira else MOTIVO_BANDA_OK

    return False, (MOTIVO_TRASEIRA_ACIMA if traseira
                   else MOTIVO_ACIMA_DA_BANDA)


def no_alvo(search, listing, analysis) -> bool:
    """O portao propriamente dito. Ver `explica_alvo` para o porque de cada
    passo — esta funcao existe so para quem nao precisa do motivo."""
    return explica_alvo(search, listing, analysis)[0]
