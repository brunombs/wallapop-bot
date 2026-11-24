"""Orquestrador da fila de IA: escolhe quem entra no lote e o que sai dele.

A extracao propriamente dita mora em `app/ai/extract.py`; aqui fica so a
politica: quem esta pronto para ser analisado, em que ordem, em lotes de que
tamanho, e o que acontece com o resultado (nota, portao premium, notificacao
por busca vinculada).
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import timedelta

from sqlalchemy import and_, exists, or_, select
from sqlalchemy.orm import aliased

from app.ai.confirm import confirm_batch
from app.ai.extract import esquecer_o_juiz, extract_batch
from app.ai.portao import no_alvo
from app.ai.providers import AllProvidersExhausted
from app.ai.score import SCORE_VERSION, rescore, score_analysis
from app.config import Config
from app.db import make_session_factory, utcnow
from app.models import Analysis, Listing, ListingSearch, Notification, Search
from app.products.base import (
    VEREDITO_FORA_DO_ESCOPO, VEREDITO_SEM_PALAVRA, VEREDITO_TITULO_NOVO,
)

logger = logging.getLogger(__name__)

# Quanto o anuncio espera pelo detalhe antes de ser analisado sem ele. O
# detalhe (descricao completa e atributos) melhora muito a extracao, mas o
# orcamento anti-ban e finito e num pico de anuncios novos ele nao alcanca
# todos no mesmo ciclo. Sem este limite, o anuncio que ficou de fora do
# orcamento esperaria para sempre, calado: analisar so com titulo e preco e
# pior que analisar com detalhe, e MUITO melhor que nunca analisar.
ESPERA_POR_DETALHE_MIN = 15

# Teto de analises que o repontuador acorda por ciclo (ver
# `repontuar_pendentes`). A repontuacao nao gasta cota nenhuma, mas o ciclo do
# worker roda a cada 5 s e o acervo de producao tem dezenas de milhares de
# linhas: sem teto, este passo sozinho passaria o ciclo inteiro no banco.
REPONTUACAO_POR_CICLO = 50
REPONTUACAO_COOLDOWN = timedelta(hours=6)

# Volta atual do revezamento entre perfis, para deslocar quem comeca. So importa
# quando o limite e menor que o numero de perfis (orcamento quase esgotado): sem
# o deslocamento, a ordem alfabetica entregaria todas as sobras ao mesmo perfil
# para sempre.
_volta = 0


def _do_perfil(base, chave: str | None):
    """`base` restrito a um perfil. NULL nao casa com `==`, entao tem ramo."""
    if chave is None:
        return base.where(Analysis.profile_key.is_(None))
    return base.where(Analysis.profile_key == chave)


def perfis_com_fila(session, base) -> list[str | None]:
    """Os perfis que TEM trabalho nesta fila.

    Publico porque quem dimensiona o lote precisa do mesmo numero que o
    repartidor usa para calcular a cota: enquanto os dois contam por conta
    propria, o limite e a divisao podem divergir, e a divergencia aparece como
    lote menor do que o provedor aceita. Silencio puro, porque o lote pequeno
    funciona, so custa N vezes mais caro (a cota e por REQUISICAO).
    """
    coluna = base.with_only_columns(Analysis.profile_key).order_by(None)
    return list(session.execute(coluna.distinct()).scalars().all())


def fila_por_perfil(session, base, ordenacao, limite: int,
                    lote: int = 1) -> list[Analysis]:
    """Ate `limite` analises de `base`, repartidas entre os perfis que tem fila.

    A fila era por data e nada mais, o que era justo por acidente enquanto havia
    um perfil so. Deixa de ser no momento em que uma busca e muito maior que as
    outras: ordenados por data, os milhares de anuncios de uma busca larga ficam
    na frente e o perfil pequeno nao recebe requisicao nenhuma nesse periodo.

    A regra e simples: divide o limite do ciclo entre os perfis que TEM
    trabalho, e o que um nao usa o outro aproveita. Ninguem fica parado, e
    ninguem monopoliza.
    """
    global _volta
    if limite <= 0:
        return []
    if lote > 1:
        return _fila_em_lotes_cheios(session, base, ordenacao, limite, lote)

    perfis = perfis_com_fila(session, base)
    if len(perfis) <= 1:
        return list(session.execute(
            base.order_by(*ordenacao).limit(limite)).scalars().all())

    _volta += 1
    ordem = sorted(perfis, key=lambda k: (k is None, k or ""))
    desloc = _volta % len(ordem)
    ordem = ordem[desloc:] + ordem[:desloc]

    # Divisao inteira arredonda para baixo de proposito: e melhor sobrar para a
    # segunda passada (que distribui por demanda real) do que estourar o teto.
    cota = max(1, limite // len(ordem))
    escolhidas: list[Analysis] = []
    vistas: set[int] = set()
    for chave in ordem:
        for analysis in session.execute(
                _do_perfil(base, chave).order_by(*ordenacao)
                .limit(cota)).scalars():
            escolhidas.append(analysis)
            vistas.add(analysis.id)

    # Segunda passada: a cota que um perfil nao tinha como usar vira trabalho de
    # quem tem fila. Sem ela, o revezamento deixaria requisicao parada com
    # anuncio esperando, que e o oposto do que ele existe para fazer.
    sobra = limite - len(escolhidas)
    if sobra > 0:
        escolhidas.extend(session.execute(
            base.where(Analysis.id.not_in(vistas))
            .order_by(*ordenacao).limit(sobra)).scalars())

    # `cota` arredonda para CIMA quando o limite e menor que o numero de perfis
    # (o `max(1, ...)`), entao a soma pode passar do teto. O corte aqui e o que
    # mantem o orcamento sendo um teto de verdade.
    return escolhidas[:limite]


def _fila_em_lotes_cheios(session, base, ordenacao, limite: int,
                          lote: int) -> list[Analysis]:
    """A mesma justica entre perfis, so que contada em CHAMADAS, nao anuncios.

    Dividir `limite` anuncios entre os perfis dava lote de 3 quando havia tres
    perfis com fila (22/11/2026: 3,5 anuncios por chamada com o lote em 8). A
    cota e por requisicao, entao lote pela metade custa o dobro. Aqui o ciclo
    paga `ceil(limite / lote)` chamadas, cada perfil da vez recebe um lote
    inteiro, e o revezamento (`_volta`) passa a vez para o proximo no ciclo
    seguinte. Chamada que sobra (poucos perfis com fila) vira mais um lote de
    quem ainda tem anuncio esperando.
    """
    global _volta
    chamadas = max(1, -(-limite // lote))
    ordem = sorted(perfis_com_fila(session, base),
                   key=lambda k: (k is None, k or ""))
    if not ordem:
        return []
    _volta += 1
    desloc = _volta % len(ordem)
    ordem = ordem[desloc:] + ordem[:desloc]

    escolhidas: list[Analysis] = []
    vistas: set[int] = set()
    while chamadas > 0:
        andou = False
        for chave in ordem:
            if chamadas <= 0:
                break
            consulta = _do_perfil(base, chave)
            if vistas:
                consulta = consulta.where(Analysis.id.not_in(vistas))
            pegou = list(session.execute(
                consulta.order_by(*ordenacao).limit(lote)).scalars())
            if not pegou:
                continue
            escolhidas.extend(pegou)
            vistas.update(a.id for a in pegou)
            chamadas -= 1
            andou = True
        if not andou:
            break
    return escolhidas


def envio_dispensado_em_sql():
    """Condicao SQL: alguma busca que cobre este anuncio dispensa envio.

    E a mesma pergunta de `sweeps.alguma_busca_dispensa_envio`, escrita em SQL
    porque aqui ela entra no WHERE de uma fila, e nao numa checagem por anuncio
    com a sessao na mao. As duas formas TEM de concordar: se uma passar a
    aceitar o anuncio e a outra nao, o anuncio entra na fila e nunca sai, ou
    sai da fila e nunca alerta — que e exatamente o defeito que a migracao 018
    existiu para matar, so que um passo adiante no funil.
    """
    return (select(1).select_from(ListingSearch)
            .join(Search, Search.id == ListingSearch.search_id)
            .where(ListingSearch.listing_id == Listing.id,
                   ~Search.exige_envio)
            .exists())


def _fila_pendente():
    """As analises que estao prontas para entrar num lote.

    "Pronta" e ter o detalhe do anuncio OU ja ter esperado por ele demais (ver
    `ESPERA_POR_DETALHE_MIN`).

    A trava do envio aqui e a SEGUNDA copia dela no funil (a primeira e
    `sweeps.enfileirar_analise`), e por isso ela tambem virou por-busca na
    migracao 018. Enquanto so a primeira tinha mudado, os 1321 anuncios de BMW
    entravam na fila e ficavam nela para sempre, com `attempts=0`: enfileirados
    por uma trava e barrados pela outra, sem erro e sem log.
    """
    limite_de_espera = utcnow() - timedelta(minutes=ESPERA_POR_DETALHE_MIN)
    return (select(Analysis)
            .join(Listing, Listing.id == Analysis.listing_id)
            .where(Analysis.status == "pending",
                   or_(Listing.shipping.is_(True), envio_dispensado_em_sql()),
                   Listing.discarded.is_(False), Listing.status != "gone",
                   or_(Listing.detail_fetched.is_(True),
                       Analysis.created_at <= limite_de_espera)))


def buscas_vinculadas(session, listing_id: str) -> list[Search]:
    """Buscas vivas que cobrem o anuncio, na ordem em que foram criadas."""
    return list(session.execute(
        select(Search).join(ListingSearch, ListingSearch.search_id == Search.id)
        .where(ListingSearch.listing_id == listing_id,
               Search.active.is_(True), Search.archived.is_(False))
        .order_by(Search.created_at, Search.id)).scalars().all())


def _analise_pode_notificar_busca(session, analysis: Analysis,
                                  search: Search) -> bool:
    """Baseline sensor nunca converte outro acervo de baseline em alerta."""
    if analysis.trigger != "sensor_baseline":
        return True
    vinculo = session.get(ListingSearch, (analysis.listing_id, search.id))
    return vinculo is not None and not vinculo.discovered_in_baseline


def _vendedor_liberado(session, listing: Listing, search: Search) -> bool:
    """A trava do vendedor suspeito, que nasce LIGADA em toda busca.

    Ligada por padrao desde 24/11/2026 (combinado em 22/11): o dono viu a mao
    e preferiu calar; a busca que quiser ver tudo desliga. Ligada, ela cala o
    anuncio de conta suspeita (`app.ai.vendedor`).

    Chama `avalia_vendedor` com a data DO ANUNCIO, e nao a de hoje nem a
    coluna `Seller.veredito`: o veredito sobre um anuncio nao pode mudar so
    porque o tempo passou (a conta do golpista "envelhecia" e virava
    estabelecida 30 dias depois). A coluna existe so para quem filtra dentro
    do SQL (a mediana).

    `desconhecido` NUNCA cala. A coleta e melhor esforco e falha por motivos
    banais (balde do dia cheio, timeout, conta que sumiu); calar o que nao se
    mediu transformaria uma falha de rede em alerta perdido, em silencio.
    """
    if not search.bloquear_vendedor_suspeito:
        return True
    if listing.seller_id is None:
        return True
    from app.ai.vendedor import SUSPEITO, avalia_vendedor, data_do_anuncio
    from app.models import Seller

    vendedor = session.get(Seller, listing.seller_id)
    quando = data_do_anuncio(listing) or utcnow()
    return avalia_vendedor(vendedor, quando)[0] != SUSPEITO


def should_notify(session, listing: Listing, search: Search,
                  analysis: Analysis) -> bool:
    """Decisao por par (anuncio, busca): cada busca tem seu corte e seu chat.

    O gate sensor/alerta (T1.15, porte do ADR 0006 do scrapper-olx-ai) mora SO
    aqui: a varredura, a persistencia e a pontuacao seguem identicas para uma
    busca sensor, so o enfileiramento da Notification e cortado.

    Recebe a ANALISE inteira, e nao so o score: desde a spec dos alvos de
    compra (30/08/2026) a pergunta "este anuncio interessa a esta busca?" e do
    `app.ai.portao.no_alvo`, e ela olha tambem preco, variante e teto. Um score
    solto nao teria como responder — e `score is None` deixou de significar
    "cala": significa "nao sei o preco de mercado", e abaixo do teto ha o que
    dizer mesmo assim.
    """
    # TERCEIRA copia da trava do envio, e a ultima do funil. Aqui a pergunta e
    # facil, porque a busca ESPECIFICA esta na mao: nao ha por que consultar as
    # outras buscas do anuncio. Uma busca que exige envio nunca alerta anuncio
    # sem ele; uma busca de carro alerta.
    if listing.shipping is not True and search.exige_envio:
        return False
    if not search.notify_enabled:  # sensor: alimenta a mediana em silencio
        return False
    if not search.baseline_done and not search.notify_backlog:
        # acervo anterior ao fim da propria baseline fica calado por padrao;
        # depois da baseline (baseline_done=True) este ramo nunca mais barra.
        return False
    if listing.reserved or listing.discarded:
        return False
    if not no_alvo(search, listing, analysis):
        return False
    if not _vendedor_liberado(session, listing, search):
        return False
    # "Tem destino?" e pergunta do ROTEAMENTO, nao da coluna crua: desde que o
    # forum existe, `chat_id` vazio e a configuracao NORMAL (a busca fala no
    # chat global, no topico dela) e ate a recomendada pelo painel. Testar
    # `search.chat_id` aqui barrava justamente essa configuracao, em silencio
    # — sem erro, sem log, sem alarme, so um topico eternamente vazio.
    # `resolve_route` e a fonte unica da regra de destino (chat proprio, ou
    # chat global; e o topico que so cai para o global junto com o chat), e
    # por isso e ela quem responde.
    #
    # Import local, e nao no topo: `app.telegram` ja importa de
    # `app.ai.confirm`, e um import de `app.telegram` no topo deste modulo
    # arrisca ciclo. Mesmo padrao dos `from app.telegram import enqueue_alert`
    # locais logo abaixo.
    from app.telegram import resolve_route

    if not resolve_route(session, search)[0]:
        return False
    pending = session.execute(select(Notification.id).where(
        Notification.listing_id == listing.id,
        Notification.search_id == search.id,
        Notification.status == "pending")).first()
    if pending is not None:
        return False
    sent_prices = session.execute(select(Notification.price_at).where(
        Notification.listing_id == listing.id,
        Notification.search_id == search.id,
        Notification.status == "sent")).scalars().all()
    for price in sent_prices:
        if price is not None and abs(price - listing.price) < 0.01:
            return False
    return True


def _price_drop_action(status: str | None, drop_pct: float, realert_pct: float,
                       discarded_manual: bool) -> str:
    """O que fazer com a linha de Notification do par (anuncio, busca) quando
    o preco cai. Porte de reaberturas.py:_price_drop_action da OLX (T1.16).

    - descarte manual -> "skip", SEMPRE: e veredito humano e final (o dono
      clicou em descartar), e nenhuma queda de preco o revoga, nem quando o
      par nunca tinha sido notificado.
    - status None (o par nunca teve linha) -> "enqueue": segue o caminho
      normal de notificacao, sem exigir limiar nenhum de queda (quem nunca
      viu o anuncio nao precisa de uma queda GRANDE para ve-lo agora, so de
      nota suficiente).
    - "failed" -> "reopen": a falha foi de ENVIO, nao decisao sobre o
      anuncio, e por isso reabre mesmo com queda pequena.
    - "sent" com queda >= `realert_pct` (o `Search.price_drop_pct` daquela
      busca) -> "realert": quem ja recebeu o anuncio ve o preco novo, com o
      cabecalho de queda.
    - qualquer outro caso (linha pendente, ou queda pequena em cima de um
      envio ja feito) -> "skip": a repontuacao de graca ja aconteceu antes
      desta funcao ser chamada, so a mensagem fica de fora.
    """
    if discarded_manual:
        return "skip"
    if status is None:
        return "enqueue"
    if status == "failed":
        return "reopen"
    if status == "sent" and drop_pct >= realert_pct:
        return "realert"
    return "skip"


def _queda_do_par(notif: Notification | None, listing: Listing,
                  drop_global: float) -> float:
    """Quanto o preco caiu DESDE O ULTIMO ENVIO daquele par (anuncio, busca).

    A regua tinha de ser essa e nao era: medida contra o preco imediatamente
    anterior, a rebaixa gradual (-6%, -6%, -6%, um comportamento comum de
    vendedor) acumula -17% sobre o preco que o dono viu e nunca cruza os 10% em
    passo nenhum. Quem ja recebeu o anuncio a 100 quer saber quanto ele caiu
    desde os 100, nao desde ontem.

    A regua vale nos dois sentidos: o vendedor que subiu para 200 e depois
    "baixou" para 150 nao gera realerta para quem viu 100, porque a conta do
    par da negativa.

    Sem linha enviada (par nunca notificado, ou pendente/falho) fica a queda
    global, que e a regua que aqueles estados usam.
    """
    if notif is None or notif.status != "sent" or not notif.price_at:
        return drop_global
    return 100 * (notif.price_at - listing.price) / notif.price_at


@dataclass(frozen=True)
class PriceDropWork:
    listing_id: str
    previous_price: float


def _ultima_concluida(session, listing_id):
    return session.execute(
        select(Analysis).where(Analysis.listing_id == listing_id,
                               Analysis.status == "done")
        .order_by(Analysis.id.desc()).limit(1)).scalars().first()


def prepare_price_drop(session, cfg: Config, listing: Listing,
                       previous_price: float | None) -> PriceDropWork | None:
    """Registra trabalho sem rede; sem retrato, a coleta pode pedir extracao."""
    if (not previous_price or listing.price >= previous_price
            or _ultima_concluida(session, listing.id) is None):
        return None
    return PriceDropWork(listing.id, previous_price)


def _candidaturas_da_queda(session, listing, analysis, previous_price):
    drop_pct = 100 * (previous_price - listing.price) / previous_price
    candidatos = []
    for search in buscas_vinculadas(session, listing.id):
        if not search.notify_enabled:  # sensor nunca realerta (T1.15)
            continue
        notif = session.execute(select(Notification).where(
            Notification.listing_id == listing.id,
            Notification.search_id == search.id)).scalars().first()
        action = _price_drop_action(notif.status if notif else None,
                                    _queda_do_par(notif, listing, drop_pct),
                                    search.price_drop_pct, listing.discarded)
        if action == "skip":
            continue
        if not should_notify(session, listing, search, analysis):
            continue
        candidatos.append((search.id, action))
    return candidatos


def _repontuar_queda(sf, cfg, work, pontuar):
    with sf() as s:
        listing = s.get(Listing, work.listing_id)
        analysis = _ultima_concluida(s, work.listing_id)
        if (listing is None or analysis is None
                or listing.price >= work.previous_price):
            return None
        # Preco novo invalida selo, veto e prosa, mas nao o contador de uso.
        esquecer_o_juiz(analysis)
        pontuar(s, cfg, listing, analysis)
        candidatos = _candidaturas_da_queda(
            s, listing, analysis, work.previous_price)
        analysis_id = analysis.id
        s.commit()
        return analysis_id if candidatos else None


def finish_price_drops(sf, pool, cfg: Config, works: list[PriceDropWork],
                       *, enqueue=None, pontuar=None) -> int:
    """Repontua, fecha a sessao, confirma e reavalia cada par antes de avisar."""
    if enqueue is None:
        from app.telegram import enqueue_alert as enqueue
    if pontuar is None:
        pontuar = score_analysis
    count = 0
    # Uma pagina pode repetir o mesmo anuncio. O primeiro preco anterior e
    # a origem da queda; cada par so e enfileirado uma vez.
    por_anuncio = {}
    for work in works:
        por_anuncio.setdefault(work.listing_id, work)
    for work in por_anuncio.values():
        analysis_id = _repontuar_queda(sf, cfg, work, pontuar)
        if analysis_id is None:
            continue
        try:
            confirm_batch(sf, pool, cfg, [(work.listing_id, analysis_id)])
        except Exception as exc:  # noqa: BLE001 - fail-open por decisao
            logger.warning("Confirmacao premium indisponivel na queda de preco "
                           "do anuncio %s: %s", work.listing_id,
                           _porque_faltou_o_juiz(exc))
        with sf() as s:
            listing = s.get(Listing, work.listing_id)
            analysis = _ultima_concluida(s, work.listing_id)
            if (listing is None or analysis is None or analysis.id != analysis_id
                    or analysis.deal_confirmed is False
                    or listing.price >= work.previous_price):
                continue
            for search_id, action in _candidaturas_da_queda(
                    s, listing, analysis, work.previous_price):
                enqueue(s, listing, analysis,
                        reason=("new" if action == "enqueue" else "price_drop"),
                        search=s.get(Search, search_id), realert=action == "realert")
                count += 1
            s.commit()
    return count


def handle_price_drop(session, cfg: Config, listing: Listing, prev_price: float,
                      enqueue=None, pontuar=None, pool=None) -> int | None:
    """Adaptador legado: persiste e fecha a coleta antes de confirmar.

    Chamadores que acumulam anuncios devem usar prepare/finish_price_drops.
    Sem retrato pronto continua devolvendo None, para pedir extracao.
    """
    work = prepare_price_drop(session, cfg, listing, prev_price)
    if work is None:
        return None
    sf = make_session_factory(session.get_bind())
    session.commit()
    session.close()
    return finish_price_drops(sf, pool, cfg, [work], enqueue=enqueue, pontuar=pontuar)


def notificar_vinculo_novo(sf, listing_id: str, search_id: int,
                           enqueue=None, pool=None, cfg: Config | None = None) -> bool:
    """Aplica uma busca nova ao retrato existente, sem repetir a extracao.

    A extracao e por anuncio e ja aconteceu na busca que o viu primeiro. Um
    selo premium existente e reutilizado; sem selo, apenas a confirmacao roda
    antes de aplicar o corte desta busca.

    O filtro `Analysis.score.is_not(None)` saiu daqui: ele era um portao
    escondido dentro de uma consulta, e desde a spec dos alvos de compra
    "sem nota" nao e mais sinonimo de "cala". Quem decide e o `should_notify`
    logo abaixo, que e o unico lugar onde a decisao deve morar.
    """
    if enqueue is None:
        from app.telegram import enqueue_alert as enqueue
    with sf() as session:
        analysis = _ultima_concluida(session, listing_id)
        listing = session.get(Listing, listing_id)
        search = session.get(Search, search_id)
        if (analysis is None or listing is None or search is None
                or not should_notify(session, listing, search, analysis)):
            return False
        analysis_id = analysis.id
        precisa_confirmar = analysis.deal_confirmed is None
    # Um selo existente vale para todas as buscas do mesmo anuncio/retrato.
    # Sem decisao, este novo vinculo e uma candidatura nova e precisa tentar o
    # juiz antes de entrar na fila. Falha do juiz continua fail-open.
    if precisa_confirmar:
        try:
            confirm_batch(sf, pool, cfg, [(listing_id, analysis_id)])
        except Exception as exc:  # noqa: BLE001 - fail-open por decisao
            logger.warning("Confirmacao premium indisponivel no novo vinculo "
                           "do anuncio %s: %s", listing_id,
                           _porque_faltou_o_juiz(exc))
    # Para esta busca o anuncio e novidade, qualquer que tenha sido o gatilho da
    # analise que a outra busca ja pagou.
    with sf() as session:
        analysis = _ultima_concluida(session, listing_id)
        listing = session.get(Listing, listing_id)
        search = session.get(Search, search_id)
        if (analysis is None or analysis.id != analysis_id
                or listing is None or search is None
                or analysis.deal_confirmed is False
                or not should_notify(session, listing, search, analysis)):
            return False
        enqueue(session, listing, analysis, reason="new", search=search)
        session.commit()
        return True


def veredito_em_sql(analise):
    """Condicao SQL: esta linha de `analise` e um veredito que a volta ao ar
    nao apaga (o retrato, a recusa da IA ou um corte pelo titulo).

    Fonte unica para as varreduras (`sweeps._tem_veredito`, que decide se o
    anuncio volta a fila) e para a fila (`_fechar_repeticoes`, que fecha a
    repeticao que ja estava nela). Recebe a entidade (ou um `aliased`) para
    poder ser usada numa subconsulta sobre a propria tabela.
    """
    return or_(analise.status == "done",
               and_(analise.status == "skipped",
                    or_(analise.is_product.is_(False),
                        analise.verdict.in_((VEREDITO_FORA_DO_ESCOPO,
                                             VEREDITO_SEM_PALAVRA)))))


MOTIVO_REPETICAO = "pulado: anuncio ja tinha veredito"


def _fechar_repeticoes(session, heartbeat=None) -> int:
    """Fecha sem IA a pendente de anuncio que JA tem veredito.

    O codigo novo nao cria mais essa repeticao (`sweeps._tem_veredito`), mas a
    fila de producao chegou a 3.213 pendentes assim em 23/11/2026, cerca de
    tres dias de cota gastos para ouvir de novo "nao e o produto". A unica
    reabertura legitima, o titulo novo depois de uma recusa, leva a marca
    `VEREDITO_TITULO_NOVO` e passa.
    """
    anterior = aliased(Analysis)
    pendentes = session.execute(
        select(Analysis).where(
            Analysis.status == "pending",
            or_(Analysis.verdict.is_(None),
                Analysis.verdict != VEREDITO_TITULO_NOVO),
            exists().where(anterior.listing_id == Analysis.listing_id,
                           anterior.id != Analysis.id,
                           veredito_em_sql(anterior)))
    ).scalars().all()
    for analysis in pendentes:
        if heartbeat is not None:
            heartbeat()
        analysis.status = "skipped"
        analysis.verdict = MOTIVO_REPETICAO
        analysis.analyzed_at = utcnow()
    return len(pendentes)


def _fechar_sem_ia(session, motivo: str, heartbeat=None) -> int:
    """Anuncio descartado ou fora do ar sai da fila sem gastar requisicao."""
    pendentes = session.execute(
        select(Analysis).join(Listing, Listing.id == Analysis.listing_id)
        .where(Analysis.status == "pending",
               or_(Listing.discarded.is_(True), Listing.status == "gone"))
    ).scalars().all()
    for analysis in pendentes:
        if heartbeat is not None:
            heartbeat()
        analysis.status = "skipped"
        analysis.verdict = motivo
        analysis.analyzed_at = utcnow()
    return len(pendentes)


def _lotes(analises: list[Analysis], tamanho: int) -> list[list[str]]:
    """Os ids do ciclo, agrupados por perfil e fatiados no tamanho do lote.

    Um lote pertence a UM perfil, sempre: o prompt carrega as regras e o schema
    daquele produto, e misturar perfis significaria mandar as regras de MacBook
    junto com um anuncio de oculos.
    """
    por_perfil: dict[str | None, list[str]] = {}
    for analysis in analises:
        por_perfil.setdefault(analysis.profile_key, []).append(
            analysis.listing_id)
    lotes: list[list[str]] = []
    for ids in por_perfil.values():
        for inicio in range(0, len(ids), max(1, tamanho)):
            lotes.append(ids[inicio:inicio + tamanho])
    return lotes


def _porque_faltou_o_juiz(exc: Exception) -> str:
    """A causa REAL da falta do juiz, em uma linha, para o log.

    O aviso que vai ao Telegram (`AVISO_SEM_JUIZ`) nao nomeia causa nenhuma, de
    proposito: quem monta a mensagem nao sabe por que o juiz faltou. Aqui,
    sabe. `AllProvidersExhausted` ja carrega o motivo de CADA modelo da cadeia
    ("cota" x "provedor", com o detalhe), justamente para separar "acabou a
    cota de hoje" de "a chave foi recusada" ou "o modelo respondeu 404" — e
    essa distincao e o que decide se o dono espera amanha ou vai mexer na
    configuracao agora.
    """
    if isinstance(exc, AllProvidersExhausted):
        if not exc.motivos:
            return "nenhum modelo disponivel (sem detalhe)"
        return "; ".join(f"{modelo}: {causa} ({detalhe})"
                         for modelo, (causa, detalhe) in exc.motivos.items())
    return f"{type(exc).__name__}: {exc}"


def _candidatos_a_confirmar(session, analises: list[Analysis]) -> list[tuple[Listing, Analysis]]:
    """As analises que estao prestes a alertar ALGUEM e ainda nao tem decisao
    do juiz (T1.14). So estas pagam a chamada premium: a mesma restricao do
    `_deal_decision`/`should_notify`, pontuada aqui de novo porque a decisao
    do juiz precisa saber quem esta de fato prestes a sair."""
    candidatos: list[tuple[Listing, Analysis]] = []
    for analysis in analises:
        # `score is None` NAO exclui mais: desde os alvos de compra ele
        # significa "sem mediana", e o anuncio abaixo do teto vai alertar do
        # mesmo jeito. Quem vai alertar paga o juiz — essa e a regra.
        if analysis.deal_confirmed is not None:
            continue
        listing = session.get(Listing, analysis.listing_id)
        if listing is None:
            continue
        for search in buscas_vinculadas(session, listing.id):
            if not _analise_pode_notificar_busca(session, analysis, search):
                continue
            if should_notify(session, listing, search, analysis):
                candidatos.append((listing, analysis))
                break
    return candidatos


def _resolver(sf, pool, cfg: Config, ids: list[int], enqueue, pontuar,
              heartbeat=None) -> None:
    """Pontua, confirma (o portao premium da T1.14) e notifica o que o lote
    acabou de extrair.

    A confirmacao roda ENTRE a pontuacao e o enfileiramento, so para quem vai
    de fato ser notificado (ADR 0026 da OLX): veta o ENVIO, nunca o numero (o
    score de `pontuar` ja esta gravado e nao muda aqui), e um juiz
    indisponivel nunca impede o alerta (fail-open, T1.14).
    """
    ids = sorted(set(ids))
    candidatos_ids: list[int] = []
    for analysis_id in ids:
        if heartbeat is not None:
            heartbeat()
        # A estatistica consulta o banco, mas nenhuma transacao de escrita
        # atravessa a pontuacao do proximo anuncio.
        with sf() as s:
            analysis = s.get(Analysis, analysis_id)
            if analysis is None or analysis.status != "done":
                continue
            listing = s.get(Listing, analysis.listing_id)
            if listing is None:
                continue
            pontuar(s, cfg, listing, analysis)
            s.commit()
            if analysis.status == "done" and _candidatos_a_confirmar(s, [analysis]):
                candidatos_ids.append(analysis_id)

    if candidatos_ids:
        # Somente ids sobrevivem entre etapas; a confirmacao recebe um
        # retrato recarregado e nenhuma sessao externa permanece aberta.
        with sf() as s:
            candidatos = list(s.execute(
                select(Listing.id, Analysis.id)
                .join(Analysis, Analysis.listing_id == Listing.id)
                .where(Analysis.id.in_(candidatos_ids), Analysis.status == "done")
                .order_by(Analysis.id)).all())
        try:
            confirm_batch(sf, pool, cfg, candidatos)
        except Exception as exc:  # noqa: BLE001 - fail-open por decisao (o juiz
            # veta o envio, nunca o numero): erro de LLM aqui nao pode bloquear
            # a fila, so deixar os candidatos sem decisao (None).
            logger.warning("Confirmacao premium indisponivel para %d candidato(s): %s",
                           len(candidatos), _porque_faltou_o_juiz(exc))

    tamanho = max(1, cfg.ai_batch_size)
    for inicio in range(0, len(ids), tamanho):
        with sf() as s:
            analises = s.execute(
                select(Analysis).where(Analysis.id.in_(ids[inicio:inicio + tamanho]),
                                       Analysis.status == "done")
                .order_by(Analysis.id)).scalars().all()
            for analysis in analises:
                if heartbeat is not None:
                    heartbeat()
                # Sem nota, o teto ainda pode liberar. So o veto explicito
                # cala; juiz indisponivel continua fail-open (None).
                if analysis.deal_confirmed is False:
                    continue
                listing = s.get(Listing, analysis.listing_id)
                if listing is None:
                    continue
                for search in buscas_vinculadas(s, listing.id):
                    if not _analise_pode_notificar_busca(s, analysis, search):
                        continue
                    if should_notify(s, listing, search, analysis):
                        reason = ("new" if analysis.trigger == "sensor_baseline"
                                  else analysis.trigger)
                        enqueue(s, listing, analysis, reason=reason,
                                search=search)
            s.commit()


def repontuar_pendentes(sf, pool, cfg: Config,
                        limite: int = REPONTUACAO_POR_CICLO, enqueue=None,
                        pontuar=None, heartbeat=None) -> int:
    """Acorda a "espera por comparaveis" quando a base cresce (T1.22, F7).

    `compute_reference` promete que a analise sem amostra suficiente ESPERA
    ("eles estao vindo", `ref_kind="none"`), mas nada re-executava a
    pontuacao: `rescore` nao tinha chamador e `score_analysis` so roda na
    extracao e na queda de preco. Na pratica, os primeiros anuncios de TODA
    variante nova, e o acervo inteiro das primeiras semanas de producao,
    ficavam com `score=None` para sempre, salvo se o proprio preco caisse. O
    contador do painel ("2 de 5") existia; a espera e que nunca terminava.

    Barato por construcao: a repontuacao e PURA (sem rede, sem IA), entao o que
    este passo custa e consulta de banco. O `carona` entra junto com o `none`
    porque uma busca nova criada depois muda a resposta dos dois.

    TETO por ciclo e ordem por `scored_at` ASC: o ciclo do worker roda a cada
    5 s e nao pode virar uma varredura do acervo inteiro. Como cada passagem
    reescreve `scored_at`, o rodizio cobre todo o backlog. Sem nota, cada
    analise espera seis horas antes de tentar novamente.

    O ramo por VERSAO existe porque `ref_kind="ambiguous"` (o anuncio que o
    catalogo da epoca nao soube identificar) nunca era alcancado pelos dois
    outros valores, e e justamente ele que uma abertura de escopo re-deriva —
    foi o caso do iPhone 12 Pro. E limitado por construcao: `score_analysis`
    grava `SCORE_VERSION` em TODOS os seus caminhos de saida, entao cada
    aumento de versao custa UMA passagem pelo acervo afetado e depois cala.
    """
    if enqueue is None:
        from app.telegram import enqueue_alert as enqueue
    if pontuar is None:
        pontuar = rescore
    cutoff = utcnow() - REPONTUACAO_COOLDOWN
    with sf() as s:
        ids = list(s.execute(
            select(Analysis.id)
            .where(Analysis.status == "done",
                   or_(Analysis.score_version.is_(None),
                       Analysis.score_version < SCORE_VERSION,
                       and_(Analysis.score.is_(None),
                            Analysis.ref_kind.in_(("none", "carona")),
                            or_(Analysis.scored_at.is_(None),
                                Analysis.scored_at < cutoff))))
            .order_by(Analysis.scored_at, Analysis.id)
            .limit(limite)).scalars().all())
    if not ids:
        return 0
    # O MESMO funil da extracao: pontua, passa pelo portao premium e so entao
    # notifica. Uma nota que nasce aqui tem de valer exatamente o que vale uma
    # que nasce no lote.
    # Com heartbeat, como a fila de IA: sem ele, 50 repontuacoes lentas
    # somadas passavam dos 600 s do watchdog (ciclo de reinicios de 11/2026).
    _resolver(sf, pool, cfg, ids, enqueue, pontuar, heartbeat=heartbeat)
    return len(ids)


def process_pending(sf, pool, cfg: Config, limit: int = 10, enqueue=None,
                    pontuar=None, heartbeat=None) -> int:
    """Um ciclo da fila de IA. `limit` e o teto de ANUNCIOS, arredondado para
    cima em lotes inteiros (`cfg.ai_batch_size`): o que o ciclo paga e
    `ceil(limit / lote)` requisicoes, cada uma com um lote cheio quando ha fila.

    Devolve quantas analises sairam de `pending` (extraidas, recusadas ou
    fechadas sem IA).
    """
    if enqueue is None:
        from app.telegram import enqueue_alert as enqueue
    if pontuar is None:
        pontuar = score_analysis
    with sf() as s:
        feitos = _fechar_sem_ia(
            s, "pulado: anuncio descartado ou fora do ar", heartbeat=heartbeat)
        feitos += _fechar_repeticoes(s, heartbeat=heartbeat)
        escolhidas = fila_por_perfil(
            s, _fila_pendente(),
            # Mais recente primeiro: oferta boa some em minutos, e o anuncio
            # novo nao pode esperar atras de um acumulado (22/11/2026: 1.910
            # pendentes antigos na frente de tudo). Quem ja falhou vai para o
            # fim, como antes.
            [Analysis.attempts, Analysis.created_at.desc(), Analysis.id.desc()],
            limit, lote=max(1, cfg.ai_batch_size))
        # Guarda os IDs exatos escolhidos antes da extracao. Reconsultar por
        # anuncio depois incluiria analises irmas ja concluidas fora do limite.
        lotes = [(ids, [a.id for a in escolhidas if a.listing_id in ids])
                 for ids in _lotes(escolhidas, cfg.ai_batch_size)]
        s.commit()
    for ids, analysis_ids in lotes:
        with sf() as s:
            anuncios = [lst for lst in (s.get(Listing, i) for i in ids)
                        if lst is not None]
        try:
            feitos += extract_batch(
                sf, pool, cfg, anuncios, heartbeat=heartbeat)
        except AllProvidersExhausted:
            # Ninguem atendeu: a fila fica intacta, sem tentativa queimada, e o
            # proximo ciclo remonta o mesmo lote quando a cota renovar.
            break
        _resolver(sf, pool, cfg, analysis_ids, enqueue, pontuar,
                  heartbeat=heartbeat)
    return feitos
