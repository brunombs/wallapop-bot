"""Definição e registro dos perfis de produto."""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from typing import Callable

# Condições reconhecidas (comuns a todos os produtos)
CONDITIONS = [
    "novo", "excelente", "bom", "regular", "defeito_leve", "defeito_grave", "pecas", "unknown",
]
# Condições que não entram na base de referência nem podem ser "oportunidade"
EXCLUDED_CONDITIONS = ("pecas", "defeito_grave")

# O MENU de estado do Wallapop, em `type_attributes.condition` do detalhe. Os
# valores são fechados e iguais em toda categoria (`un_opened`, `in_box`,
# `new`, `as_good_as_new`, `good`, `fair`, `has_given_it_all`), então aqui a
# régua é o próprio valor, e não um sufixo de nome de campo.
#
# Isto é deliberadamente agnóstico ao perfil: `spec_props` já nomeia chaves de
# `type_attributes`, mas é lista por perfil e nasce vazia em vários deles,
# então não serve como fonte de verdade sobre "o vendedor declarou o quê".
#
# O que, no menu, é declaração de defeito. Só este lado do menu tem uso: ver
# `estado_declarado` para o porquê de o lado bom não valer nada.
_ESTADO_DEFEITO = {"has_given_it_all"}   # "lo ha dado todo", o unico lado-defeito do menu


# Os vereditos gravados sem IA. Moram aqui, e nao em `app/sweeps.py`, porque
# a fila de IA e a saude do perfil (painel) tambem os leem, e nenhum dos dois
# pode importar as varreduras.
VEREDITO_FORA_DO_ESCOPO = "fora do escopo do perfil"
VEREDITO_SEM_PALAVRA = "titulo sem a palavra do produto"
# Marca da analise reaberta porque o titulo mudou depois de uma recusa: e o
# que impede a fila de fecha-la como repeticao.
VEREDITO_TITULO_NOVO = "reaberto: titulo novo"


def titulo_comparavel(titulo: str | None) -> str:
    """Título sem acento e em minúsculas, para as travas lidas sobre ele."""
    texto = unicodedata.normalize("NFKD", titulo or "")
    return texto.encode("ascii", "ignore").decode().lower()


def sem_palavra_do_produto(perfil: "ProductProfile", titulo: str | None) -> bool:
    """O título não nomeia o produto do perfil? Então nem vale detalhe e IA."""
    if perfil.palavra_do_produto is None:
        return False
    return perfil.palavra_do_produto.search(titulo_comparavel(titulo)) is None


def estado_declarado(attrs: dict | None) -> str | None:
    """O que o vendedor CLICOU no menu de estado do Wallapop, cru, ou None.

    Existe para uma coisa só: cruzar a declaração de DEFEITO com o texto (ver
    `declarou_defeito`). O lado bom do menu (`new`, `as_good_as_new`) não vale
    nota em lugar nenhum, e é de propósito.

    O motivo é que este campo é a afirmação mais barata do anúncio: custa um
    clique e ninguém confere. Deixá-lo entrar no prompt de extração junto dos
    demais atributos estruturados sugeriria ao modelo um `condition` bom, o que
    somaria nota e, pior, abriria a curva paciente de desconto, aquela que faz
    um desconto absurdo ainda virar alerta. Ou seja: clicar "como nuevo"
    compraria credibilidade para um preço fora da curva.

    O que se lê aqui é o VALOR DE MÁQUINA (`has_given_it_all`), nunca o texto de
    exibição ("Lo ha dado todo"): o normalizador do detalhe guarda os dois, em
    `condition_value` e em `condition`, justamente porque esta função compara
    com uma lista fechada e a frase em espanhol não casa com nada dela.

    A ordem de leitura é `condition_value` primeiro e `condition` depois, e a
    segunda perna não é decoração: o atributo cru da API vem como
    `{"value": ..., "title": ..., "text": ...}`, e um `attrs` que não passou
    pelo normalizador (payload guardado, teste, uma origem futura) ainda carrega
    o dicionário inteiro. O que NÃO vale é a string de exibição achatada, e é
    por isso que a segunda perna só aceita `dict`: aceitar texto solto aqui
    faria "Lo ha dado todo" e "Como nuevo" caírem no mesmo silêncio de antes,
    sem nada acusar.
    """
    fechado = (attrs or {}).get("condition_value")
    if fechado:
        return str(fechado)
    valor = (attrs or {}).get("condition")
    return valor.get("value") if isinstance(valor, dict) else None


# O separador com que TÍTULO e DESCRIÇÃO viram o "texto forte" de um anúncio.
#
# Um espaço não serve, e o motivo é de dinheiro: juntar os dois campos com
# espaço APAGA o limite entre eles, e um título que termina no nome do modelo
# ("Apple Watch Ultra") seguido de uma descrição que começa em número ("2
# cargadores incluidos") vira "...ultra 2 cargadores...". O perfil do Watch lê
# aquele "2" como geração e mede um Ultra 1 contra a mediana do Ultra 2.
#
# O ponto final é o que os perfis reconhecem como fim de ideia (ver
# `_texto_pausado` em `app/products/watch.py`).
PAUSA_ENTRE_CAMPOS = ". "


def texto_forte(*partes: str | None) -> str:
    """Título e descrição num texto só, com o limite entre eles PRESERVADO.

    CONTRATO para quem montar o texto forte que vai à corroboração: use esta
    função, nunca um `" ".join`. Campo vazio é descartado, e o que já termina em
    pontuação de frase não ganha um ponto a mais.
    """
    limpas = [str(p).strip() for p in partes if p and str(p).strip()]
    if not limpas:
        return ""
    saida = limpas[0]
    for parte in limpas[1:]:
        separador = " " if saida[-1] in ".,;:!?" else PAUSA_ENTRE_CAMPOS
        saida += separador + parte
    return saida


def declarou_defeito(attrs: dict | None) -> bool:
    """O menu do Wallapop diz "lo ha dado todo" (`has_given_it_all`).

    Sozinho não faz nada: pode ser erro de clique. Só pesa quando o TEXTO do
    vendedor confirma o defeito, e aí a régua de quem rebaixa e quanto é do
    perfil (`grave_defect_rx`), não desta função.
    """
    return (estado_declarado(attrs) or "") in _ESTADO_DEFEITO


@dataclass(frozen=True)
class ProductProfile:
    key: str                    # identificador estável, ex: "macbook"
    display_name: str           # nome exibido, ex: "MacBook"
    noun: str                   # substantivo p/ os prompts, ex: "MacBook"
    prompt_rules: str           # regras de extração específicas do produto
    extra_fields: dict          # propriedades do schema JSON além das comuns
    # data extraída -> (variant_key, fallback_key, lista de specs assumidas)
    build_keys: Callable[[dict], tuple[str | None, str | None, list[str]]]
    label: Callable[[str | None], str]  # variant_key -> rótulo humano
    spec_props: tuple[str, ...]  # chaves de type_attributes p/ a linha de specs
    example_url: str = ""        # exemplo de busca do Wallapop p/ o dashboard
    # Nome no PLURAL, para os cabeçalhos que agrupam ("Produtos em geral",
    # "Veículos (carros e motos)", "iPhones"). Existe porque o painel colava um
    # "s" no fim do `display_name` quando ele não terminava em "s", e nome
    # terminado em parêntese virava "Produtos (geral)s". Português não se
    # pluraliza por sufixo, então cada perfil DECLARA o seu.
    #
    # Vazio = usa o `display_name` como está.
    display_name_plural: str = ""
    # BIBLIOTECA de regras por família de produto: (gatilho, texto). O bloco só
    # entra no prompt quando o gatilho casa com o título de algum anúncio DO
    # LOTE (ver `build_extraction_prompt`).
    #
    # Existe por causa do perfil genérico, que aceita qualquer produto de
    # consumo e por isso quer acumular conhecimento sobre muitos deles (placa de
    # vídeo hoje, iPad, teclado e monitor depois). Uma única `prompt_rules`
    # crescendo até 500 linhas não custaria cota (a cota do bot é por
    # REQUISIÇÃO por dia, e as regras vão uma vez por lote de 15-20 anúncios),
    # mas custaria ATENÇÃO: quem atende o volume é um `flash-lite`, e afogar a
    # regra que separa iPad Air 4 de iPad Air 5 em quatrocentas linhas sobre
    # GPU degrada a extração de tudo. Com o gatilho, a biblioteca cresce sem
    # que o prompt de um lote de mouses cresça junto.
    #
    # O gatilho lê SÓ o título, nunca a descrição: descrição é o campo onde o
    # vendedor escreve à vontade, e deixá-la escolher qual regra entra no prompt
    # daria a um terceiro hostil uma alavanca sobre a instrução do modelo.
    prompt_blocks: tuple[tuple["re.Pattern[str]", str], ...] = ()
    # variant_key -> True se a variante é imprecisa demais para avaliar preço
    # (ex: MacBook Intel sem ano). Fica fora da base de referência e sem alerta.
    is_ambiguous: Callable[[str | None], bool] = lambda _vk: False
    # CORROBORAÇÃO (ADR 0008 da OLX): (data_extraído, texto_forte, texto_fraco)
    # → (data_efetivo, evidência). O LLM às vezes INVENTA specs com convicção
    # ("MacBook Pro" sem uma spec no texto → pro_m2_16_256 com confiança 1,0);
    # esta função, determinística, mantém na chave de variante só o que tem
    # evidência. texto_forte = título+descrição (palavra do vendedor);
    # texto_fraco = atributos estruturados do Wallapop (auto-preenchidos,
    # mentem chip). None = perfil sem corroboração (tudo passa).
    corroborate: Callable[[dict, str, str], tuple[dict, dict]] | None = None
    # data EFETIVO (o payload DEPOIS de `corroborate`) -> descrição curta do que
    # o catálogo não reconheceu, ou None. Só é consultado quando o anúncio É do
    # produto mas nenhuma chave saiu: é o modelo novo que a lista fechada
    # rejeita calada (ADR 0018 da OLX).
    #
    # EFETIVO, e não bruto, e o contrato é este porque o bruto erra dos DOIS
    # lados num perfil com corroboração (medido no Ray-Ban Meta, T1.11):
    #
    # - a spec que a IA INVENTOU e o texto não confirma continua no bruto, então
    #   o anúncio some calado justamente no caso que a corroboração existe para
    #   pegar (lá: a IA alega "gen 2" sem eco nenhum);
    # - a spec que o TEXTO declara e a IA omitiu não está no bruto, então o
    #   painel conta como "não declarado" um anúncio que declarou (lá: a IA
    #   omite e o vendedor escreveu "gen 1", que é fora do corte e sai calado).
    #
    # O payload efetivo é o único que sabe as duas coisas, porque é o que a
    # chave de variante também usa: contar no painel o que não bate com a chave
    # seria um número que não explica nada.
    #
    # Perfil SEM `corroborate` não vê diferença (efetivo == bruto).
    #
    # DEVER de quem escreve `corroborate`: o efetivo apaga o que não tem
    # evidência, e apagar demais mata este aviso. Quando a informação que o
    # painel precisa não cabe no campo normal (o MacBook zera o `chip` tanto
    # para "ninguém confirmou o M3" quanto para "o catálogo não conhece este
    # M5 Ultra", e os dois casos têm destinos opostos), o jeito é um campo
    # PARALELO no efetivo (lá: `chip_desconhecido`), que `build_keys` não lê.
    # Assim o aviso sobrevive e nenhuma chave nasce de dado sem evidência.
    unknown_spec: Callable[[dict], str | None] = lambda _d: None
    # data BRUTO do LLM -> item do catálogo que a IA recusou alegando não
    # existir, ou None. É o inverso do unknown_spec: lá o catálogo não conhece o
    # modelo (e quem avisa é o painel); aqui o catálogo conhece e a IA é que
    # está errada, então o anúncio volta para a fila em vez de morrer calado
    # (ADR 0019 da OLX). Só consultado quando a IA recusou o anúncio.
    #
    # BRUTO aqui, ao contrário do `unknown_spec`, e de propósito: o que interessa
    # é o que a IA DISSE, inclusive (e principalmente) o que ela disse errado. A
    # evidência textual não entra na conta, porque a recusa mora na lista
    # `inconsistencies`, que a corroboração não toca.
    denied_spec: Callable[[dict], str | None] = lambda _d: None
    # A régua do que é DEFEITO GRAVE, por perfil. Roda sobre a lista `defects`
    # do LLM (frases curtas e diretas), não sobre a descrição inteira.
    #
    # Era global e calibrada para MacBook, onde tela trincada realmente condena
    # o aparelho. Num iPhone, tela trincada é troca de peça barata e é o tipo de
    # anúncio que se compra para revender: zerar significava que ele nunca
    # viraria alerta, a nenhum preço.
    #
    # None = nenhum defeito declarado é grave por si só.
    grave_defect_rx: "re.Pattern[str] | None" = None
    # Sinais lidos direto do TEXTO do vendedor (título + descrição completa),
    # devolvidos como nomes de flag. Complementa o `defects` do LLM em vez de
    # substituí-lo, por dois motivos:
    #
    # 1. O prompt corta o meio da descricao longa (sobram o comeco e o fim),
    #    e o aviso de defeito ("obs: face id off") pode estar no trecho cortado.
    # 2. Sendo código puro, roda de novo em cada rescore de graça: melhorar uma
    #    regex corrige todo o histórico sem gastar cota (ADR 0001 da OLX).
    #
    # None = perfil sem esta trilha (é o caso do MacBook).
    text_flags: Callable[[str], list[str]] | None = None
    # Ajuste em pontos que este produto aplica ao score, a partir do payload
    # derivado (`analysis.extracted`, já com as `flags`). Positivo soma.
    #
    # Existe porque o score genérico conhecia `battery_cycles`, um campo que só
    # o MacBook tem. Com os pesos do iPhone chegando, ele acumularia a quirk de
    # cada produto até virar o lugar onde todo produto vaza.
    score_penalty: Callable[[dict], float] = lambda _ext: 0.0
    # Reducao, em euros, aplicada ao preco de referencia ANTES de calcular a
    # margem. Serve para defeitos recuperaveis cujo custo/desvalorizacao e
    # especifico do produto (bateria, tela, biometria, peca nao original).
    # Zero significa que o perfil nao conhece um ajuste monetario para o caso.
    reference_discount_eur: Callable[[dict], float] = lambda _ext: 0.0
    # Título -> True quando o anúncio está fora do escopo comercial deste
    # perfil. Consultado na PERSISTÊNCIA, para o anúncio já nascer `skipped` e
    # não gastar a requisição do enriquecimento, que é o recurso escasso.
    #
    # Recebe só o título, e não o anúncio inteiro, de propósito: os atributos
    # estruturados da plataforma já auto-preencheram "M1" em MacBook Intel (ADR
    # 0022 da OLX), e pular por causa deles seria perder um negócio sem nunca
    # saber.
    out_of_scope: Callable[[str], bool] = lambda _titulo: False
    # A palavra do produto, que o TÍTULO precisa ter para o anúncio ir à IA,
    # lida sobre o título sem acento e em minúsculas (`titulo_comparavel`).
    # Inclui os erros de digitação comuns ("wach", "mackbook", "ipone").
    #
    # Existe porque a busca do Wallapop devolve muito anúncio de outro produto
    # ("iphone 12 pro" traz Xiaomi 12 Pro), e cada um pagava detalhe e IA para
    # ouvir "não é o produto". Medido em 22/11/2026, nos últimos 30 dias: corta
    # 33% das análises e ~160 detalhes por dia, perdendo 12 iPhones de verdade
    # (nenhum virou alerta). None = perfil sem esta trava (genérico).
    palavra_do_produto: "re.Pattern[str] | None" = None
    # Perfil SEM catálogo fechado monta a chave a partir do que a IA leu, e a
    # IA reinventa a grafia a cada lote: "playstation 5 slim" hoje, "ps5 slim"
    # amanhã. Cada grafia junta 3 anúncios, nenhuma chega aos 5 mínimos, e as
    # duas ficam mudas para sempre, sem erro e sem log.
    #
    # Ligado, o prompt recebe as chaves que este perfil JÁ produziu, para a IA
    # reutilizar em vez de reinventar. MacBook e iPhone derivam a chave de uma
    # regra fechada e não têm o que convergir, então ficam no padrão.
    afirma_chaves_conhecidas: bool = False
    # AQUI HAVIA `intrinsic_score`: uma nota 0-100 que não vinha do desconto
    # contra a mediana, estreada pelo perfil de mini PC (uso próprio, onde a
    # pergunta é "esta máquina serve?" e não "está abaixo do mercado?").
    #
    # Saiu junto com o mini PC em 01/08/2026, e o motivo fica registrado porque
    # a armadilha continua de pé para quem reintroduzir a ideia: o perfil
    # calculava o processador e guardava em `eff["_cpu"]` (o payload EFETIVO),
    # mas `derive` regrava `analysis.extracted` a partir do payload BRUTO do
    # LLM (app/ai/extract.py) e descarta o efetivo. A nota lia `_cpu` de lá,
    # achava vazio e devolvia 0.0 para TODA máquina. Resultado medido em
    # produção: 4.968 anúncios coletados, 4.226 analisados, maior nota já
    # produzida = 3 contra um limiar de 70, zero alertas em quatro dias.
    #
    # Ou seja: quem quiser nota intrínseca de novo precisa primeiro fazer
    # `derive` preservar o payload efetivo. Sem isso, o perfil nasce mudo e
    # nada no sistema reclama.
    # Piso de preço (EUR inteiros) abaixo do qual o anúncio é ignorado tanto na
    # base de comparáveis quanto na amostra de exemplos: existe contra preço
    # SIMBÓLICO ("1 EUR", "10 EUR"), o "me chama" que o vendedor usa em vez de
    # anunciar o preço real. O padrão (100 EUR) foi calibrado só com produto
    # Apple, onde nada custa menos que isso. Perfil de produto barato (fone,
    # ferramenta, instrumento) precisa BAIXAR este piso, senão nunca reúne um
    # comparável sequer: `ref_count` fica preso em 0 para sempre, em silêncio,
    # sem erro e sem log.
    ref_price_floor_eur: int = 100
    # Quantos caracteres da descricao vao ao prompt da extracao. A cota e por
    # requisicao, entao perfil cujo fato decisivo vem no fim do texto (carro:
    # pneus, ITV, embreagem) pode pedir mais.
    limite_descricao: int = 700


# O que o CÓDIGO define, preenchido no import de cada módulo de perfil. É a
# verdade de base e nunca é alterado em tempo de execução: quem sobrescreve
# escreve no `_EFETIVO`, e apagar o override devolve exatamente isto.
_REGISTRY: dict[str, ProductProfile] = {}
# O mesmo perfil com o que o painel sobrescreveu (migração 030 da OLX, que
# ainda vai ter equivalente aqui). Preenchido por `app/products/overrides.py`,
# que é quem fala com o banco: este módulo não conhece `Session` nem tabela,
# para `get_profile` continuar sendo leitura pura de memória (ela é chamada por
# anúncio dentro do filtro de escopo, `fora_do_escopo` na OLX, e não pode
# custar uma consulta).
_EFETIVO: dict[str, ProductProfile] = {}
_DEFAULT = "generico"


def register(profile: ProductProfile) -> None:
    _REGISTRY[profile.key] = profile
    # Um perfil re-registrado (só acontece em teste) invalida a sobreposição
    # antiga, que foi calculada em cima da versão anterior.
    _EFETIVO.pop(profile.key, None)


def get_profile(key: str | None) -> ProductProfile:
    """Perfil pela chave; cai no padrão (generico) se desconhecido/nulo."""
    k = key or ""
    return _EFETIVO.get(k) or _REGISTRY.get(k) or _EFETIVO.get(_DEFAULT) or _REGISTRY[_DEFAULT]


def all_profiles() -> list[ProductProfile]:
    """Os perfis EFETIVOS: os de código e os que o painel criou.

    Os de código vêm primeiro e em ordem de registro, e os criados depois em
    ordem alfabética. Ordem estável importa mais do que parece: é ela que
    define a ordem do `<select>` de tipo de produto e a dos grupos da aba
    Modelos, e uma lista que dança a cada recarga é uma lista em que ninguém
    encontra nada duas vezes no mesmo lugar.
    """
    de_codigo = list(_REGISTRY)
    criados = sorted(k for k in _EFETIVO if k not in _REGISTRY)
    return [get_profile(k) for k in (*de_codigo, *criados)]


def perfis_de_codigo() -> list[ProductProfile]:
    """Os perfis como o código os define, ignorando sobreposição.

    Serve a quem precisa mostrar a diferença (o painel, para o botão "voltar ao
    padrão") e a quem precisa recalculá-la (`app/products/overrides.py`).
    """
    return list(_REGISTRY.values())


def aplicar_efetivos(mapa: dict[str, ProductProfile]) -> None:
    """Troca o registro efetivo inteiro, de uma vez.

    De uma vez, e não perfil a perfil, porque o worker analisa enquanto isto
    roda: substituir o conteúdo num `clear()`+`update()` deixa a janela em que
    o registro está pela metade menor que a de reconstruí-lo item a item.

    A partir da T1.21 (aba de perfis) existem chamadores de VERDADE em
    threads diferentes ao mesmo tempo (o worker, no ciclo dele, e as
    requisições da API, cada uma na sua thread do threadpool do FastAPI): um
    `clear()` seguido de `update()` NÃO é atômico, e a janela entre os dois
    é onde `get_profile` de um perfil sobrescrito ou criado cairia
    transitoriamente no genérico (o registro está momentaneamente vazio ali).
    A troca é por REATRIBUIÇÃO DE PONTEIRO (`global` + `_EFETIVO = dict(...)`)
    porque isso É atômico sob o GIL: qualquer leitor em qualquer momento vê
    OU o dict antigo inteiro, OU o novo inteiro, nunca uma mistura.

    Quem precisar do dict inteiro para inspeção (teste, `all_profiles`) tem
    que ler `_EFETIVO` pelo MÓDULO (`app.products.base._EFETIVO` ou
    `import ... as base; base._EFETIVO`) e não por um `from ... import
    _EFETIVO` de nome solto: esse import congela a referência no objeto de
    quando foi importado e nunca mais enxergaria a troca.
    """
    global _EFETIVO
    _EFETIVO = dict(mapa)


def default_profile_key() -> str:
    return _DEFAULT
