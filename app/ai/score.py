"""Etapa 2, avaliacao de oportunidade. A ESTATISTICA e a unica juiza do preco.

O preco de referencia vem do PROPRIO banco (mediana aparada dos comparaveis do
mesmo perfil), e a IA nunca inventa preco de mercado: o LLM extrai atributos
(etapa 1) e, mais adiante, confirma a identificacao (etapa 3), mas nao tem por
onde mexer neste numero. Como este modulo e PURO (sem rede, sem IA), repontuar o
acervo inteiro nunca custa cota, e melhorar a curva corrige o historico de graca.

Porte de `app/ai/score.py` da OLX, com precos em euros e as adaptacoes de
esquema anotadas em cada funcao.
"""
from __future__ import annotations

import logging
import statistics
from datetime import timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.ai.extract import (
    derive,
    invalida_confirmacao_se_o_retrato_mudou,
    o_que_o_juiz_ve,
    payload,
)
from app.config import Config
from app.db import utcnow
from app.ai.vendedor import SUSPEITO
from app.models import Analysis, Listing, Seller
from app.products import get_profile
from app.products.base import EXCLUDED_CONDITIONS

logger = logging.getLogger(__name__)

# Bumpe quando mudar a curva ou as regras: e o seletor do backlog de
# repontuacao. Comeca do 1 porque a numeracao e LOCAL deste bot; a da OLX
# chegou a 16 carregando a historia dela, que aqui nao existe.
SCORE_VERSION = 5   # 4 -> 5: `unknown` e as classes saudaveis passam a
                    # formar UMA amostra so (ver `_reference_conditions`)

# Duas curvas de desconto -> score base, escolhidas pela QUALIDADE DA EVIDENCIA
# (ADR 0008 da OLX). A historia em tres atos:
#   1. O sino punia desconto grande para todo mundo, e silenciava a cauda
#      legitima (35-55% off), que e onde mora o lucro grande.
#   2. Remover o braco descendente confiando em `confidence` e `defects` como
#      defesas nao funcionou: os dois estavam quebrados ("MacBook" a R$ 800
#      pontuou 91 la). Revertido em 40 minutos.
#   3. Agora a defesa existe DE VERDADE: corroboracao textual no codigo. Um
#      anuncio cuja spec identificadora tem eco na palavra do vendedor, com
#      envio (compra protegida), sem defeito e sem inconsistencia merece a curva
#      PACIENTE (o desconto grande e oportunidade). Todo o resto fica na curva
#      DESCONFIADA (o sino original).
#
# Os valores sao os da OLX, validados em producao la, e nao ha razao para
# recalibra-los sem dado deste mercado: o eixo e o DESCONTO RELATIVO contra a
# propria mediana, que nao muda de significado ao trocar de moeda ou de pais.
_BELL_ANCHORS = [
    (-0.15, 18), (0.0, 42), (0.10, 66), (0.18, 82), (0.28, 90),
    (0.35, 74), (0.42, 52), (0.55, 22), (1.0, 8),
]
# Evidencia forte: mesma subida, queda bem mais tardia e suave. A 39% da ~84
# (alerta); a 55% da ~63 (nao alerta, mas visivel no topo do painel); a 80% da
# ~32 (desconto absurdo segue suspeito mesmo corroborado, porque golpista
# tambem escreve spec no titulo).
_BELL_ANCHORS_TRUSTED = [
    (-0.15, 18), (0.0, 42), (0.10, 66), (0.18, 82), (0.28, 90),
    (0.45, 80), (0.60, 55), (0.80, 32), (1.0, 20),
]


def _interp(pts: list[tuple[float, float]], d: float) -> float:
    if d <= pts[0][0]:
        return float(pts[0][1])
    if d >= pts[-1][0]:
        return float(pts[-1][1])
    for (x0, y0), (x1, y1) in zip(pts, pts[1:], strict=False):  # o 2o e 1 mais curto
        if x0 <= d <= x1:
            return y0 + (y1 - y0) * (d - x0) / (x1 - x0)
    return 40.0


# A spec que IDENTIFICA o produto tem nome diferente em cada perfil: no MacBook
# e o `chip`, no iPhone e no iPad e o `model`, no Watch e no Ray-Ban e a
# `geracao`. Todas ocupam a MESMA linha da tabela de corroboracao ("spec que
# identifica: eco na palavra do vendedor"), e por isso valem o mesmo aqui. Na
# OLX o portao pedia literalmente `chip`, e por isso NENHUM iPhone alcancava a
# curva paciente: o perfil dele nunca grava essa chave.
#
# A lista e FECHADA de proposito. `variante` (o motor declarativo do generico e
# dos perfis criados pela UI) fica de fora porque aquela corroboracao prova a
# CONFIGURACAO de um produto que ninguem identificou por catalogo: nao ha lista
# fechada por tras dela. Tirar ou por um nome aqui e decisao de politica, e o
# teste `test_nunca_grava_a_chave_chip` do motor e a tranca do outro lado.
_SPECS_QUE_IDENTIFICAM = ("chip", "model", "geracao")


def _strong_evidence(listing: Listing, analysis: Analysis) -> bool:
    """A cauda de desconto so abre para quem PROVOU o que e.

    No lugar do OLX Pay entra o envio (Wallapop Envios): a compra protegida
    pela plataforma e o que neutraliza o golpe de pagamento, mesma logica.
    `shipping is True` e exigido; None (desconhecido) NAO abre a curva paciente,
    porque ausencia do campo no payload nao e promessa de nada.

    Todos os criterios sao verificaveis por codigo: a spec que identifica o
    aparelho com eco na palavra do vendedor (nao no campo auto-preenchido do
    Wallapop), envio, nenhum defeito declarado, nenhuma divergencia entre as
    fontes, e confianca alta DEPOIS do cap da corroboracao.

    O teste de condicao e NEGATIVO (nao pode ter defeito), e nao positivo (tinha
    de ser novo/excelente/bom). A versao positiva seria a brecha do menu de
    estado do Wallapop: um clique em "como nuevo" abriria a curva paciente e
    compraria credibilidade para um preco fora da curva. Com o menu fora do
    prompt (ver `_ad_block` em extract.py), muito anuncio honesto sai como
    `unknown` porque o vendedor simplesmente nao escreveu sobre conservacao, e a
    versao positiva fecharia a porta justamente para eles.

    ADAPTACAO: `analysis.extracted` aqui e uma COLUNA DE TEXTO com o JSON
    (na OLX era JSONB, ja dicionario), entao a leitura passa por `payload`.
    """
    ext = payload(analysis)
    ev = ext.get("evidence") or {}
    return (
        any(ev.get(spec) == "text" for spec in _SPECS_QUE_IDENTIFICAM)
        and listing.shipping is True
        and not ext.get("defects")
        and not ext.get("inconsistencies")
        and (analysis.confidence or 0) >= 0.7
        and analysis.condition not in ("pecas", "defeito_grave", "defeito_leve")
    )


def _bell(d: float, trusted: bool = False) -> float:
    """Score base a partir do desconto, com pico na faixa de bom negocio real."""
    return _interp(_BELL_ANCHORS_TRUSTED if trusted else _BELL_ANCHORS, d)


def trimmed_median(prices: list[float], trim_ratio: float = 0.1) -> float | None:
    """Mediana descartando os 10% mais baratos e mais caros (anti-outlier).

    Lista curta cai para a mediana simples: com n < 10 o `k` e zero e nada e
    aparado, o que e proposital. Aparar de uma amostra minima jogaria fora
    justamente o que sustenta a mediana, e o `or prices` e o cinto que impede a
    lista de sair vazia se o corte comer tudo.
    """
    if not prices:
        return None
    prices = sorted(prices)
    k = int(len(prices) * trim_ratio)
    trimmed = prices[k : len(prices) - k] or prices
    return float(statistics.median(trimmed))


# O ultimo RETRATO conhecido de cada anuncio, e so ele.
#
# Adaptacao de esquema sem equivalente na OLX, e e dinheiro: la a analise era
# uma por anuncio (`list_id` era a chave), aqui `Analysis` e uma por GATILHO
# (uma no "new", outra a cada "price_drop"). Sem esta trava, o anuncio que
# baixou de preco entraria DUAS vezes na amostra, puxando a mediana para o
# proprio preco, que e justamente o que mais destoa do mercado. E a chave velha
# de uma re-extracao corrigida continuaria pesando numa mediana que nao e mais
# a dele.
#
# `is_product is not None` e o que separa retrato de FILA: a analise que a queda
# de preco acabou de enfileirar ainda nao tem veredito nenhum, e se ela contasse
# como a mais nova o anuncio SUMIRIA da base de todo mundo ate o proximo lote
# rodar. Uma onda de quedas encolheria a amostra da variante inteira e calaria
# os alertas dela, em silencio. Com o filtro, vale a ultima analise que de fato
# olhou o anuncio; a recusa da IA (is_product=False) segue valendo, e tira o
# anuncio da base, que e o certo.
_ULTIMA_ANALISE = (
    select(func.max(Analysis.id))
    .where(Analysis.listing_id == Listing.id,
           Analysis.is_product.is_not(None))
    .correlate(Listing)
    .scalar_subquery()
)


def reference_prices(session: Session, cfg: Config, key: str, key_col,
                     exclude_listing_id: str, profile_key: str,
                     conditions: str | tuple[str, ...]) -> list[float]:
    """Os precos comparaveis de uma chave, em euros.

    SEM filtro por busca, e essa e a decisao que a associacao N:N destravou: o
    anuncio nao pertence mais a uma busca, e duas buscas sobrepostas descrevem o
    mesmo mercado. Agregar por busca fatiava a amostra e dava medianas
    diferentes para o mesmo modelo. A referencia e global POR PERFIL.
    """
    cutoff = utcnow() - timedelta(days=cfg.ref_window_days)
    piso = get_profile(profile_key).ref_price_floor_eur
    if isinstance(conditions, str):
        conditions = (conditions,)
    rows = session.execute(
        select(Listing.price)
        .join(Analysis, Analysis.listing_id == Listing.id)
        .where(
            key_col == key,
            Analysis.id == _ULTIMA_ANALISE,
            # So compara com anuncios do MESMO produto. Hoje e quase redundante
            # (as chaves de cada perfil nao colidem), mas isso e CONVENCAO DE
            # NOME, nao regra: um perfil futuro que gerasse "air_5_64" (iPad
            # Air?) misturaria a mediana de tablet com a de notebook em
            # silencio, sem erro e sem log. Aqui a separacao vira regra.
            Analysis.profile_key == profile_key,
            Analysis.is_product.is_(True),
            # Condicao e parte do contrato da referencia, nao uma penalidade
            # tardia no score. Isso impede que aparelhos baratos com defeito
            # derrubem a mediana de um aparelho saudavel (e vice-versa).
            Analysis.condition.in_(conditions),
            Analysis.condition.not_in(EXCLUDED_CONDITIONS),
            Listing.price.is_not(None),
            Listing.price > piso,  # ignora "1 EUR"/preco simbolico, piso do PERFIL
            Listing.first_seen_at > cutoff,
            Listing.id != exclude_listing_id,
            Listing.discarded.is_(False),
            # Vendedor SUSPEITO fica fora da amostra (03/09/2026). O anuncio
            # isca — PS5 a 200 EUR num mercado de 400 — nao e um comparavel
            # barato, e um preco que nao existe: ninguem vai entregar aquilo.
            # Enquanto ele contava, puxava a mediana para baixo e fazia o
            # acervo honesto parecer caro, ou seja, calava desconto de verdade.
            #
            # A COBERTURA E PARCIAL de proposito, e isso e aceitavel: so tem
            # vendedor conhecido quem passou pelo detalhe (4.717 de 34.964 em
            # 03/09/2026). O filtro e MONOTONO — remove suspeito conhecido e
            # nunca remove bom —, entao a amostra parcialmente filtrada e
            # estritamente melhor que a de antes, e a cobertura cresce sozinha
            # dentro da janela de `ref_window_days`.
            ~select(Seller.id).where(
                Seller.id == Listing.seller_id,
                Seller.veredito == SUSPEITO).exists(),
        )
    ).scalars().all()
    return list(rows)


# `unknown` entra na amostra, e essa e a decisao que destrava a mediana de
# console e de qualquer produto cujo vendedor nao escreve sobre conservacao.
# `unknown` significa "o texto nao falou de estado" e NAO "o aparelho e ruim" —
# o proprio prompt diz isso ("`unknown` NAO e erro"), porque o menu de estado do
# Wallapop fica fora da extracao de proposito. Enquanto ele ficava de fora, o
# maior grupo do acervo era coletado, analisado e ficava invisivel para o preco
# de referencia de todo mundo.
_HEALTHY_REFERENCE_CONDITIONS = ("novo", "excelente", "bom", "unknown")


def _reference_conditions(condition: str | None) -> tuple[str, ...]:
    """Classes compativeis para formar a amostra do anuncio avaliado.

    Toda condicao SAUDAVEL compara com o conjunto saudavel inteiro, e nao so
    com a propria classe. A versao anterior mandava `excelente` comparar SO com
    `excelente`, e o efeito era o contrario do pretendido: o balde mais estreito
    era justamente o da condicao declarada, entao quem tinha informacao recebia
    a regua mais fina e mais volatil. Medido no PS5 Slim 1TB em 02/09/2026: a
    amostra caia de 22 comparaveis para 5 (o minimo aceito, onde
    `trimmed_median` nem apara), e a mediana ia de 350 EUR para 335 EUR — o
    anuncio de 335 aparecia como "0% abaixo" de um mercado que na verdade pedia
    350.

    A separacao que IMPORTA continua de pe, e e a que o comentario de
    `reference_prices` defende: classe de DEFEITO nao se mistura com aparelho
    saudavel, nos dois sentidos. `regular` e as classes de defeito seguem se
    comparando so com a propria classe.

    Defeito leve parte de um aparelho funcional em estado `bom`; o custo
    concreto do defeito reduz esse preco-alvo depois.
    """
    if condition == "defeito_leve":
        return ("bom",)
    if condition in _HEALTHY_REFERENCE_CONDITIONS or condition is None:
        return _HEALTHY_REFERENCE_CONDITIONS
    return (condition,)


def _set_reference(analysis: Analysis, prices: list[float], kind: str) -> bool:
    """Grava uma referencia utilizavel, ja liquida dos defeitos conhecidos."""
    raw_reference = trimmed_median(prices)
    if raw_reference is None:
        return False

    profile = get_profile(analysis.profile_key)
    discount = max(0.0, float(profile.reference_discount_eur(payload(analysis))))
    # Defeito leve sem custo conhecido nao pode herdar a referencia saudavel:
    # isso voltaria a afirmar margem com uma desvalorizacao inventada (zero).
    if analysis.condition == "defeito_leve" and discount == 0:
        return False

    adjusted = raw_reference - discount
    if adjusted <= 0:
        return False
    analysis.ref_price = round(adjusted, 2)
    analysis.ref_kind = kind
    return True


# COBERTURA (ADR 0015 da OLX). Uma variante so serve de referencia se alguma
# busca ativa realmente a alimenta. Medimos pelo FLUXO OBSERVADO, nao por
# declaracao do usuario nem lendo a URL da busca: funciona igual para busca
# estreita (um modelo) e ampla (qualquer Apple ate 400 EUR), nao depende do
# formato das URLs e se auto-corrige quando uma busca e criada ou apagada.
#
# O baseline desce muitas paginas UMA vez e pesca o que o buscador injeta por
# proximidade (carona); a incremental le as primeiras paginas todo dia e traz o
# que a busca de fato persegue. Dai a assinatura: carona chega num dia so.
COVERAGE_MIN_DAYS = 2
# A contagem de dias olha so os ultimos 30, e nao os 90 inteiros da janela de
# referencia. Nos 90 inteiros, uma carona que pinga um anuncio em janeiro e
# outro em marco batia os 2 dias exigidos e virava "coberta" por acidente: a
# notificacao dela ficava presa em ref_kind='none' (espera eterna por
# comparaveis que nunca vem) em vez de cair em 'carona' (filtra na hora, com o
# motivo acionavel "crie a busca"). A valvula logo abaixo e sobre VOLUME, nao
# sobre continuidade, e por isso NAO usa esta janela.
COVERAGE_WINDOW_DAYS = 30
# Valvula do 1o dia: uma busca nova traz centenas de anuncios do alvo no
# baseline e ficaria 24h muda sem isto. Carona nenhuma chega perto (na medicao
# da OLX, a maior carona tinha 14 anuncios e o menor alvo, 594). Continua na
# janela de referencia inteira (90 dias): o baseline de uma busca criada ha mais
# de um mes nao pode ficar mudo de novo so porque a outra janela e mais curta.
COVERAGE_MIN_ADS = 50


def is_covered(session: Session, cfg: Config, profile_key: str, key: str,
               key_col) -> bool:
    """A variante recebe anuncios de forma continua, ou so caiu de paraquedas?

    Propriedade da VARIANTE, nao do anuncio: nao exclui o anuncio em avaliacao
    nem aplica os filtros de comparavel (preco/condicao). Um fluxo de anuncios
    ruins ainda e um fluxo; o que ele nao da e mediana, e disso cuida
    `ref_min_samples`.

    ADAPTACAO SQLite: `func.date` no lugar do `date_trunc` do Postgres. Na OLX
    isto obrigava os testes desta funcao a rodar so com Postgres, e eles pulavam
    no CI; aqui o teste roda na mesma engine da producao.
    """
    cutoff_total = utcnow() - timedelta(days=cfg.ref_window_days)
    cutoff_dias = utcnow() - timedelta(days=COVERAGE_WINDOW_DAYS)
    total, dias = session.execute(
        select(
            func.count().filter(Listing.first_seen_at > cutoff_total),
            func.count(func.distinct(func.date(Listing.first_seen_at))).filter(
                Listing.first_seen_at > cutoff_dias
            ),
        )
        .select_from(Listing)
        .join(Analysis, Analysis.listing_id == Listing.id)
        .where(
            key_col == key,
            Analysis.id == _ULTIMA_ANALISE,
            Analysis.profile_key == profile_key,
            Analysis.is_product.is_(True),
        )
    ).one()
    return dias >= COVERAGE_MIN_DAYS or total >= COVERAGE_MIN_ADS


def compute_reference(session: Session, cfg: Config, listing: Listing,
                      analysis: Analysis) -> None:
    """Preenche ref_price/ref_count/ref_kind com fallback hierarquico.

    `ref_kind` distingue duas ausencias que parecem iguais e nao sao:
    - `none`   -> a variante e alimentada, so faltam comparaveis. A notificacao
                  ESPERA: eles estao vindo.
    - `carona` -> ninguem alimenta esta variante. A notificacao e FILTRADA: nao
                  ha o que esperar. E o unico dos dois que e acionavel (crie a
                  busca).

    ORDEM DAS PERGUNTAS: a amostra vem ANTES da cobertura, e a inversao e a
    correcao de um defeito, nao uma folga. Quem ja reuniu `ref_min_samples`
    comparaveis TEM a mediana pronta, e nenhuma medicao de fluxo futuro muda um
    numero que ja existe. A cobertura decide so o destino de quem NAO conseguiu
    amostra, que e o unico caso em que ainda ha escolha (esperar x descartar).

    Enquanto a cobertura vinha primeiro, ela vetava mediana pronta: na OLX, a
    primeira busca de veiculo analisou 62 anuncios e deixou 55 sem nota nenhuma,
    com 7 a 14 comparaveis validos esperando em cada chave, porque a valvula dos
    50 anuncios e inalcancavel quando a chave fragmenta a busca.
    """
    analysis.ref_kind = "none"
    analysis.ref_price = None
    analysis.ref_count = 0
    conditions = _reference_conditions(analysis.condition)

    if analysis.variant_key:
        prices = reference_prices(session, cfg, analysis.variant_key,
                                  Analysis.variant_key, analysis.listing_id,
                                  analysis.profile_key, conditions)
        # Grava o parcial mesmo abaixo do minimo: e o "2 de 5" que o painel
        # mostra na espera. Quem exibe mediana ja se protege pelo `ref_price`,
        # que continua None enquanto nao houver amostra.
        analysis.ref_count = len(prices)
        if len(prices) >= cfg.ref_min_samples:
            if _set_reference(analysis, prices, "exact"):
                return

    # A chave grossa so e segura quando e a UNICA identificacao disponivel.
    # Se existe variant_key, cair para fallback removeria capacidade/config e
    # mediria, por exemplo, 128 GB contra 512 GB.
    if analysis.fallback_key and not analysis.variant_key:
        prices = reference_prices(session, cfg, analysis.fallback_key,
                                  Analysis.fallback_key, analysis.listing_id,
                                  analysis.profile_key, conditions)
        analysis.ref_count = max(analysis.ref_count or 0, len(prices))
        if len(prices) >= cfg.ref_min_samples:
            analysis.ref_count = len(prices)
            if _set_reference(analysis, prices, "fallback"):
                return

    # Sem mediana segura. SO AGORA a cobertura importa, e o que ela responde e
    # "vale a pena esperar?". Existindo chave fina, apenas o fluxo dela conta;
    # a grossa nao promete comparaveis da mesma capacidade/configuracao.
    if analysis.variant_key:
        # A chave grossa tambem nao prova COBERTURA da fina: fluxo constante de
        # 512 GB nao significa que os comparaveis de 128 GB vao chegar.
        coberta = is_covered(session, cfg, analysis.profile_key,
                             analysis.variant_key, Analysis.variant_key)
    else:
        coberta = bool(
            analysis.fallback_key
            and is_covered(session, cfg, analysis.profile_key,
                           analysis.fallback_key, Analysis.fallback_key)
        )
    if not coberta:
        analysis.ref_kind = "carona"


def compute_pre_score(analysis: Analysis, listing: Listing) -> None:
    """Score estatistico 0-100 a partir do desconto vs. referencia.

    Escreve direto em `analysis.score`: aqui nao ha as duas colunas da OLX
    (pre_score e score), porque nada move o numero depois. A confirmacao premium
    da T1.14 e binaria sobre o ENVIO, nunca sobre a nota.
    """
    analysis.score = None
    analysis.discount_pct = None
    # ANTES da referencia: "pecas"/"defeito grave" e veredito sobre o APARELHO,
    # nao sobre o preco dele. Ter ou nao comparaveis nao muda nada, porque
    # nenhum numero de anuncios semelhantes transforma um aparelho para pecas em
    # oportunidade. Enquanto este teste vinha depois, um anuncio de pecas numa
    # variante magra ficava com nota None e a notificacao adiava para sempre.
    if analysis.condition in EXCLUDED_CONDITIONS:
        analysis.score = 0
        return
    if not listing.price:
        return

    d = 0.0
    if analysis.ref_price:
        d = (analysis.ref_price - listing.price) / analysis.ref_price
        analysis.discount_pct = round(d, 4)

    ext = payload(analysis)
    profile = get_profile(analysis.profile_key)
    if not analysis.ref_price:
        return
    # Curva em SINO, escolhida pela evidencia: quem PROVOU o que e usa a curva
    # paciente, e o desconto grande vira oportunidade em vez de suspeita. Todo o
    # resto fica na desconfiada. (A contradicao defects x condition ja foi
    # reconciliada na derivacao, ver `_reconciled_condition` em extract.py,
    # entao `condition` aqui e honesto.)
    score = _bell(d, trusted=_strong_evidence(listing, analysis))
    # Os dois ajustes abaixo sao juizo sobre a qualidade da REFERENCIA, e por
    # isso vem logo depois da curva, antes dos ajustes sobre o APARELHO.
    if analysis.ref_kind == "fallback":
        score -= 8  # referencia ampla (sem a configuracao exata)
    if ext.get("assumed"):
        score -= 4  # specs assumidas (config base), ja e conservador
    if ext.get("inconsistencies"):
        score -= 12
    # Ajustes residuais do produto (bonus de garantia no iPhone, por exemplo).
    # Custos de defeito nao entram aqui: ja reduziram a referencia antes da
    # margem, via `reference_discount_eur`.
    score += profile.score_penalty(ext)
    # Confianca da identificacao escala o score (baixa confianca penaliza). Ex:
    # spec valiosa vinda so do campo estruturado (sem eco no titulo/descricao)
    # chega aqui com confianca capada e, portanto, nota baixa.
    conf = analysis.confidence if analysis.confidence is not None else 0.5
    score *= 0.6 + 0.4 * max(0.0, min(1.0, conf))

    analysis.score = int(round(max(0.0, min(100.0, score))))


def score_analysis(session: Session, cfg: Config, listing: Listing,
                   analysis: Analysis) -> None:
    """Etapa 2 de um anuncio ja extraido. PURA: sem rede, sem IA, deterministica.

    E essa pureza que torna a repontuacao gratuita: mudar a politica de nota
    nunca custa uma chamada de LLM.

    Quem chama e dono do COMMIT (a OLX commitava aqui dentro): o orquestrador
    pontua o lote inteiro dentro de uma transacao so, e nao ha por que quebrar
    isso em uma transacao por anuncio.
    """
    if not analysis.is_product:
        analysis.status = "skipped"
        # A versao tambem aqui: sem isto, o backlog de repontuacao re-seleciona
        # os nao-produtos (clones, acessorios) a cada ciclo, para sempre, porque
        # eles nunca "alcancam" a versao se este ramo retorna antes de grava-la.
        analysis.score_version = SCORE_VERSION
        analysis.scored_at = utcnow()
        return

    # Sem avaliacao de preco quando:
    # - a variante e imprecisa demais para o perfil (`is_ambiguous`), OU
    # - o anuncio ficou SEM NENHUMA das duas chaves: sem chave fina e sem chave
    #   grossa nao ha com o que comparar, e nota sobre chute e pior que nota
    #   nenhuma.
    #
    # A trava exige as DUAS chaves ausentes, e nao so a fina. Nos perfis com
    # catalogo as duas nascem da mesma origem e sao nulas JUNTAS. No generico,
    # ao contrario, `variant_key=None` com `fallback_key` preenchida e estado
    # NORMAL (o vendedor nao declarou a configuracao, ou a corroboracao derrubou
    # a variante que a IA inventou), e exigir a chave fina calaria para sempre
    # todo produto cuja variante quase nunca e declarada (Ray-Ban Meta, Apple
    # Watch, PS5). Esse anuncio tem comparaveis na chave grossa, e
    # `compute_reference` ja sabe usa-los.
    if (
        analysis.variant_key is None and analysis.fallback_key is None
    ) or get_profile(analysis.profile_key).is_ambiguous(analysis.variant_key):
        analysis.ref_kind = "ambiguous"
        analysis.ref_price = None
        analysis.ref_count = 0
        analysis.discount_pct = None
        analysis.score = None
        # Colunas NOT NULL neste esquema (na OLX eram anulaveis): o vazio delas
        # e a string vazia e a lista JSON vazia, nunca None.
        analysis.verdict = ""
        analysis.risk_flags = "[]"
        analysis.score_version = SCORE_VERSION
        analysis.scored_at = utcnow()
        return

    compute_reference(session, cfg, listing, analysis)
    compute_pre_score(analysis, listing)

    analysis.score_version = SCORE_VERSION
    analysis.scored_at = utcnow()


def rescore(session: Session, cfg: Config, listing: Listing,
            analysis: Analysis) -> None:
    """Recalcula a nota sobre a extracao ja feita: a regra de hoje nos dados de
    ontem. Nunca gasta cota, porque a derivacao e a nota sao puras.

    Re-DERIVA as chaves antes de pontuar: a corroboracao e codigo sobre payload
    e texto que ja estao no banco, entao melhorar a regra corrige todo o
    historico de graca (chave, condicao reconciliada e confianca).

    E e justamente por re-derivar que ele tambem precisa desfazer a confirmacao
    premium quando o retrato julgado muda: o selo e sobre a identificacao que o
    juiz leu, e uma regua nova pode transformar o 13 Pro de 256GB que ele
    aprovou num de 128 comparado com outra mediana. Sem isto, o alerta pendente
    sairia com selo premium de outro aparelho.
    """
    antes = o_que_o_juiz_ve(analysis)
    derive(listing, analysis, get_profile(analysis.profile_key))
    invalida_confirmacao_se_o_retrato_mudou(analysis, antes)
    score_analysis(session, cfg, listing, analysis)
