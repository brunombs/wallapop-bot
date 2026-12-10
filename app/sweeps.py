"""Varreduras: baseline silenciosa, incremental (para no conhecido) e completa diaria."""
from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.ai.analyze import (
    PriceDropWork,
    finish_price_drops,
    notificar_vinculo_novo,
    prepare_price_drop,
    reavaliar_anuncio,
    veredito_em_sql,
)
from app.config import Config
from app.db import utcnow
from app.models import Analysis, Listing, ListingSearch, PricePoint, Search
from app.products import get_profile
from app.products.base import (
    VEREDITO_FORA_DO_ESCOPO,
    VEREDITO_SEM_PALAVRA,
    VEREDITO_TITULO_NOVO,
    sem_palavra_do_produto,
)
from app.telegram import notify_ops
from app.wallapop import cursor as cursor_api
from app.wallapop.client import WallapopBlocked, WallapopError
from app.wallapop.urlmap import params_for_sweep

log = logging.getLogger(__name__)

_STOP_AFTER_KNOWN = 5


# Anuncio ativo cujo detalhe tem mais de uma semana volta ao orcamento da
# varredura completa: `views`, `favorites` e o preco do detalhe sao o que o
# painel usa para medir interesse, e depois de uma semana eles ja nao descrevem
# o anuncio de hoje.
REDETALHE_DIAS = 7

# Cursor mais velho que isto e descartado e a varredura recomeca. Token de
# paginacao nao e feito para durar dias, e retomar de um cursor vencido
# gastaria a requisicao para receber um erro; alem disso, uma varredura que
# ficou dias pela metade ja nao prova cobertura de nada.
VALIDADE_DO_CURSOR_H = 24


def _bate(heartbeat) -> None:
    """Avisa quem esta vivo entre uma requisicao e outra.

    Uma varredura completa legitima passa dos 600 s do watchdog so no
    espacamento entre requisicoes; sem esta batida, o watchdog derrubaria o
    processo no meio de uma varredura que estava indo bem. Bate por PAGINA e
    por DETALHE: cabem ate 20 detalhes entre duas paginas, e a batida so por
    pagina deixava esse trecho descoberto.
    """
    if heartbeat is not None:
        heartbeat()


@dataclass
class SweepResult:
    pages: int = 0
    new: int = 0
    drops: int = 0
    gone: int = 0
    completed: bool = False


class SearchConfigError(ValueError):
    """A configuracao persistida de uma busca nao forma parametros da API."""


def _params_da_busca(search: Search, *, incremental: bool) -> dict[str, str]:
    """Decodifica `api_params` sem deixar formato corrompido chegar ao cliente."""
    try:
        params = json.loads(search.api_params)
    except (json.JSONDecodeError, TypeError) as exc:
        raise SearchConfigError("api_params nao e JSON valido") from exc
    if not isinstance(params, dict):
        raise SearchConfigError("api_params precisa ser um objeto JSON")
    return params_for_sweep(params, incremental=incremental)


_ATTRS_DE_VEICULO = ("ano", "km", "portas", "lat", "lon")


def _attrs_gravados(listing: Listing) -> dict:
    try:
        dados = json.loads(listing.attrs or "{}")
    except (TypeError, ValueError):
        return {}
    return dados if isinstance(dados, dict) else {}


def _attrs_do_item(item: dict) -> dict:
    """O que o item da BUSCA traz e vale guardar em `listings.attrs`."""
    return {**(item.get("coordenadas") or {}), **(item.get("veiculo") or {})}


def _posted_at(ms: int | None) -> datetime | None:
    if not ms:
        return None
    return datetime.fromtimestamp(ms / 1000, tz=UTC).replace(tzinfo=None)


def _envio(atual: bool | None, novo: bool | None) -> bool | None:
    """Envio novo so sobrescreve o gravado quando e conhecido.

    None nao e uma afirmacao de que o vendedor desligou o envio, e sim a
    ausencia do dict "shipping" no payload: nesse caso o valor que ja se
    conhece (da busca anterior ou do detalhe do item) vale mais que o vazio.
    Valor conhecido sempre manda, inclusive de verdadeiro para falso, que e
    como um envio desligado depois da publicacao se corrige. A regra vale nos
    dois sentidos, busca e detalhe, para nenhum dos dois apagar o outro.
    """
    return atual if novo is None else novo


def has_pending_analysis(session: Session, listing_id: str) -> bool:
    row = session.execute(select(Analysis.id).where(
        Analysis.listing_id == listing_id,
        Analysis.status == "pending")).first()
    return row is not None


def has_analysis(session: Session, listing_id: str) -> bool:
    row = session.execute(select(Analysis.id).where(
        Analysis.listing_id == listing_id)).first()
    return row is not None


def profile_key_do_anuncio(session: Session, listing_id: str) -> str | None:
    """Perfil da primeira busca que viu o anuncio, nunca reclassificado.

    Nunca reclassificado de proposito: o mesmo anuncio pode ser coberto depois
    por uma busca de outro perfil, e trocar o perfil no meio do caminho mudaria
    a chave de variante do anuncio, ou seja, o grupo com quem o preco dele e
    comparado. A mediana passaria a se mover por causa de quem entrou na busca,
    e nao por causa do mercado.
    """
    busca = session.execute(
        select(Search).join(ListingSearch,
                            ListingSearch.search_id == Search.id)
        .where(ListingSearch.listing_id == listing_id)
        .order_by(ListingSearch.first_seen_at, ListingSearch.search_id)
        .limit(1)).scalars().first()
    return busca.profile_key if busca is not None else None


def alguma_busca_dispensa_envio(session: Session, listing_id: str) -> bool:
    """Alguma busca que cobre este anuncio aceita anuncio SEM envio?

    Ao contrario de `profile_key_do_anuncio`, aqui vale QUALQUER busca ligada,
    e nao a primeira: a pergunta nao e "o que este anuncio e" (que nao pode
    mudar no meio do caminho), e sim "alguem esta esperando por ele". Uma busca
    de carro criada depois precisa poder resgatar anuncio que uma busca de
    eletronico ja tinha visto e ignorado.
    """
    return session.execute(
        select(Search.id).join(ListingSearch,
                               ListingSearch.search_id == Search.id)
        .where(ListingSearch.listing_id == listing_id,
               ~Search.exige_envio)
        .limit(1)).scalars().first() is not None


def _corte_pelo_titulo(perfil, titulo: str | None) -> str:
    """O veredito do corte pelo titulo, ou "" quando o anuncio segue.

    Dois cortes de graca, antes do detalhe e da IA: o titulo nomeia so modelo
    fora do escopo (`out_of_scope`), ou nao nomeia o produto do perfil
    (`palavra_do_produto`). Os dois sao vereditos (`_tem_veredito`): titulo
    novo e que reabre a questao.
    """
    if perfil.out_of_scope(titulo):
        return VEREDITO_FORA_DO_ESCOPO
    if sem_palavra_do_produto(perfil, titulo):
        return VEREDITO_SEM_PALAVRA
    return ""


def enfileirar_analise(session: Session, listing: Listing,
                       trigger: str) -> Analysis | None:
    """Enfileira a extracao do anuncio, uma so por vez (a fila e por anuncio).

    O anuncio FORA DO ESCOPO comercial do perfil ja nasce `skipped`, e a
    economia disso nao e a cota de IA: e a requisicao do DETALHE, que e o
    recurso escasso de verdade (o orcamento anti-ban e por ciclo e as buscas
    largas trazem muito mais anuncio do que ele alcanca). Filtrar so na frente
    da IA economizaria a cota que sobra e nao a que falta.

    O filtro le SO o titulo, e e do perfil: os atributos estruturados da
    plataforma sao auto-preenchidos e pular por causa deles seria perder um
    negocio sem nunca saber que ele existiu.
    """
    if has_pending_analysis(session, listing.id):
        return None
    # A trava do envio e da BUSCA (migracao 018), e nao global. Enquanto ela
    # valia para todo mundo, busca de carro coletava para o vazio: nenhum carro
    # tem envio no Wallapop, entao NENHUM anuncio dela chegava a ser analisado,
    # sem erro e sem log — 171 anuncios de BMW e zero analises, medido em
    # producao.
    if listing.shipping is not True and not alguma_busca_dispensa_envio(
            session, listing.id):
        return None
    profile_key = profile_key_do_anuncio(session, listing.id)
    veredito = _corte_pelo_titulo(get_profile(profile_key), listing.title)
    analysis = Analysis(listing_id=listing.id, trigger=trigger,
                        price_at=listing.price, profile_key=profile_key,
                        status="skipped" if veredito else "pending",
                        verdict=veredito)
    session.add(analysis)
    return analysis


def vale_o_detalhe(session: Session, listing: Listing,
                   analysis: Analysis | None) -> bool:
    """O anuncio merece gastar uma requisicao do orcamento de detalhe?

    Duas recusas, e as duas sao sobre nao pagar por informacao que nao muda
    decisao nenhuma: o anuncio que nasceu fora do escopo do perfil, e o preco
    SIMBOLICO abaixo do piso do perfil ("1 EUR", o "escribeme" que o vendedor
    usa em vez de anunciar o preco real).
    """
    profile_key = (analysis.profile_key if analysis is not None
                   else profile_key_do_anuncio(session, listing.id))
    perfil = get_profile(profile_key)
    if (_corte_pelo_titulo(perfil, listing.title)
            or listing.price < perfil.ref_price_floor_eur):
        return False
    # Envio desconhecido merece o detalhe justamente para decidir se o anuncio
    # pode entrar na fila; isso nao o analisa antes de a resposta ser True.
    if listing.shipping is None:
        return True
    if analysis is None or analysis.status == "skipped":
        return False
    return True


def _garante_vinculo(session: Session, listing_id: str, search_id: int,
                     *, baseline_origin: bool = False) -> bool:
    """Registra o par (anuncio, busca), devolvendo True quando ele acabou de nascer."""
    vinculo = session.get(ListingSearch, (listing_id, search_id))
    if vinculo is None:
        session.add(ListingSearch(
            listing_id=listing_id, search_id=search_id,
            discovered_in_baseline=baseline_origin,
        ))
        return True
    vinculo.last_seen_at = utcnow()
    return False


def _tem_retrato(session: Session, listing_id: str) -> bool:
    """O anuncio ja foi extraido pelo menos uma vez?"""
    return session.execute(select(Analysis.id).where(
        Analysis.listing_id == listing_id,
        Analysis.status == "done")).first() is not None


def _tem_veredito(session: Session, listing_id: str) -> bool:
    """O anuncio ja tem uma decisao que a volta ao ar nao apaga?

    Tres decisoes valem: o retrato (`done`), a recusa da IA ("nao e o
    produto") e o corte do escopo pelo titulo. Enquanto so o retrato contava,
    o anuncio recusado voltava a fila a cada ressurreicao, envio ligado ou
    queda de preco: 16.588 chamadas (19% de todas) reanalisaram recusa, e 99,4%
    foram recusadas de novo. Em 22/11/2026 isso esgotou as cotas do dia.

    A analise fechada sem IA porque o anuncio saiu do ar NAO e veredito: ela
    nunca chegou a ser decidida, e e justamente quem deve voltar a fila.
    """
    return session.execute(select(Analysis.id).where(
        Analysis.listing_id == listing_id, veredito_em_sql(Analysis))
    ).first() is not None


def queda_de_preco(session: Session, cfg: Config, listing: Listing,
                   prev_price: float | None, drop_threshold: float,
                   works: list[PriceDropWork]) -> int:
    """A queda de preco, tratada IGUAL nos tres caminhos que a observam.

    Os tres sao a varredura completa, a incremental e o detalhe re-buscado, e
    ate a T1.22 so o primeiro chamava o handler: a incremental roda a cada ~30
    min e a completa uma vez ao dia, entao quase toda queda era vista primeiro
    pela incremental, morria ali, e a completa do dia seguinte ja encontrava o
    preco NOVO, sem nada com que comparar. O sinal mais forte de oportunidade
    do sistema sumia em silencio.

    A dupla e a mesma da T1.16: anuncio com retrato repontua de graca e
    realerta reutilizando a linha do par; anuncio sem retrato nenhum cai no
    caminho caro da extracao, e so acima do limiar da busca (`price_drop_pct`),
    porque ai a queda esta pagando uma requisicao de IA.

    Acumula confirmacoes para depois do commit/close. Devolve apenas as
    quedas que ja enfileiraram extracao nesta sessao.
    """
    if not prev_price or listing.price >= prev_price:
        return 0
    work = prepare_price_drop(session, cfg, listing, prev_price)
    if work is not None:
        works.append(work)
        return 0
    drop_pct = 100 * (prev_price - listing.price) / prev_price
    # Recusado pela IA continua recusado mais barato: o preco nao muda o que
    # o anuncio e. Sem esta trava, 4.328 quedas reanalisaram recusa.
    if (drop_pct >= drop_threshold
            and not _tem_veredito(session, listing.id)
            and enfileirar_analise(session, listing, "price_drop")):
        return 1
    return 0


def upsert_listing(session: Session, search: Search,
                   item: dict, *, enqueue_analysis: bool = True,
                   analysis_trigger: str = "new",
                   baseline_origin: bool = False,
                   reavaliar: list[str] | None = None,
                   ) -> tuple[Listing, bool, float | None, bool]:
    """Grava o anuncio (global) e o vinculo com a busca que o viu.

    Devolve (anuncio, anuncio_novo, preco_anterior, vinculo_novo). O anuncio e
    procurado pelo id global: quando ele ja existe por causa de outra busca,
    anuncio_novo e falso mas vinculo_novo e verdadeiro, e e esse quarto valor
    que destrava o alerta na busca que acabou de cobri-lo.
    """
    listing = session.get(Listing, item["id"])
    criado = listing is None
    prev_price: float | None = None
    ressuscitou = False
    titulo_mudou = False
    if criado:
        listing = Listing(
            id=item["id"], title=item["title"],
            description=item["description"], price=item["price"],
            currency=item["currency"],
            shipping=item["shipping"], refurbished=item["refurbished"],
            reserved=item["reserved"], city=item["city"],
            seller_id=item["user_id"],
            web_url=(f"https://es.wallapop.com/item/{item['web_slug']}"
                     if item["web_slug"] else ""),
            image_url=item["image_url"],
            attrs=json.dumps(_attrs_do_item(item)),
            posted_at=_posted_at(item["posted_at_ms"]),
            # Write-once: a busca devolve o mesmo item a cada varredura, e
            # regravar o payload em toda passagem so gastaria escrita. O que
            # muda de verdade (preco, reservado, envio) tem coluna propria.
            raw=json.dumps(item.get("raw"), ensure_ascii=False)
            if item.get("raw") is not None else None,
        )
        session.add(listing)
        session.add(PricePoint(listing_id=listing.id, price=item["price"]))
    else:
        envio_anterior = listing.shipping
        if round(listing.price, 2) != round(item["price"], 2):
            prev_price = listing.price
            listing.price = item["price"]
            session.add(PricePoint(listing_id=listing.id, price=item["price"]))
        titulo_mudou = listing.title != item["title"]
        listing.title = item["title"]
        # Preenche o anuncio coletado antes de estes campos serem guardados;
        # o que so o detalhe traz (marca, portas) e preservado.
        novos = _attrs_do_item(item)
        if novos:
            juntos = {**_attrs_gravados(listing), **novos}
            if juntos != _attrs_gravados(listing):
                listing.attrs = json.dumps(juntos, ensure_ascii=False)
        reservado_antes = listing.reserved
        listing.reserved = item["reserved"]
        # Envio e reavaliado a cada varredura (o vendedor pode liga-lo ou
        # desliga-lo depois de publicar, e valores gravados por leitura antiga
        # do campo so se corrigem aqui).
        listing.shipping = _envio(listing.shipping, item["shipping"])
        listing.last_seen_at = utcnow()
        if listing.status == "gone":
            listing.status = "active"
            ressuscitou = True
        if reavaliar is not None and (
                (reservado_antes and not item["reserved"])
                or (ressuscitou and _tem_retrato(session, listing.id))):
            # O portao calou na hora da analise por um estado que mudou
            # (reserva, gone): quem chama reavalia depois do commit da pagina.
            reavaliar.append(listing.id)
    vinculo_novo = _garante_vinculo(
        session, listing.id, search.id, baseline_origin=baseline_origin)
    if not enqueue_analysis or criado:
        return listing, criado, prev_price, vinculo_novo
    if titulo_mudou and not _tem_retrato(session, listing.id) \
            and _tem_veredito(session, listing.id):
        # A recusa (ou o corte do escopo) foi decidida sobre o titulo ANTIGO:
        # "Movil" recusado pode virar "iPhone 13 128GB". Titulo novo e anuncio
        # novo para a IA. Quem tem retrato fica como esta. A marca no veredito
        # e o que a fila usa para NAO fechar esta reabertura como repeticao
        # (`analyze._fechar_repeticoes`).
        reaberta = enfileirar_analise(session, listing, analysis_trigger)
        if reaberta is not None and reaberta.status == "pending":
            reaberta.verdict = VEREDITO_TITULO_NOVO
    elif ((envio_anterior is not True and listing.shipping is True)
          or ressuscitou) and not _tem_veredito(session, listing.id):
        # Envio ligado depois de publicar, ou anuncio que voltou do gone.
        # Pausar e reativar e rotina de vendedor no Wallapop, e a analise que
        # estava pendente na hora em que ele saiu do ar foi fechada sem IA
        # (`_fechar_sem_ia`): sem este ramo, silencio permanente. Quem ja tem
        # veredito (retrato ou recusa) NAO volta: a volta ao ar nao apaga a
        # decisao, e re-decidir custaria cota de verdade.
        enfileirar_analise(session, listing, analysis_trigger)
    return listing, criado, prev_price, vinculo_novo


def _registra_total_remoto(search: Search, token: str | None) -> None:
    """Guarda quantos anuncios o Wallapop ainda declara ter para esta busca.

    So a primeira pagina de uma varredura NOVA serve: o `remaining_documents`
    e relativo ao ponto do cursor, entao a pagina de uma retomada mediria o que
    falta, e nao o tamanho da busca. Ausente nao apaga o valor conhecido: "nao
    veio no cursor de hoje" nao e "a busca encolheu para nada".
    """
    total = cursor_api.remaining_documents(token)
    if total is not None:
        search.total_remoto = total


def apply_detail(listing: Listing, detail: dict) -> float | None:
    """Aplica o detalhe ao anuncio e devolve o preco anterior, se ele mudou.

    O preco vem de volta porque so quem tem sessao pode gravar o `PricePoint`
    da mudanca, e este modulo prefere nao abrir uma: a funcao ja e chamada de
    dentro da transacao da pagina.
    """
    anterior: float | None = None
    preco = detail.get("price")
    if preco is not None and round(listing.price, 2) != round(float(preco), 2):
        anterior = listing.price
        listing.price = float(preco)
    if detail.get("description"):
        listing.description = detail["description"]
    veiculo = {k: v for k, v in _attrs_gravados(listing).items()
               if k in _ATTRS_DE_VEICULO}
    listing.attrs = json.dumps({**veiculo, **detail["attrs"]},
                               ensure_ascii=False)
    listing.shipping = _envio(listing.shipping, detail.get("shipping"))
    listing.condition = detail["attrs"].get("condition") or listing.condition
    listing.views = detail["views"]
    listing.favorites = detail["favorites"]
    # AQUI HAVIA a heuristica de `model_key`: uma regex sobre o titulo que
    # adivinhava "iphone 13 pro|128gb" e servia de chave dos comparaveis
    # enquanto nao havia perfis. Ela morreu com eles: quem agrupa a mediana
    # agora e `variant_key`/`fallback_key`, derivada do payload da IA com
    # corroboracao textual e catalogo por tras (app/ai/extract.py). A coluna
    # `Listing.model_key` continua no esquema para nao gastar migracao com
    # ela, mas ninguem mais a escreve nem a le.
    # O detalhe e a requisicao CARA e nao se repete de graca: o payload cru fica
    # guardado para reprocessar sem gastar o orcamento anti-ban de novo.
    if detail.get("raw") is not None:
        listing.detail_raw = json.dumps(detail["raw"], ensure_ascii=False)
    listing.detail_fetched = True
    listing.detail_fetched_at = utcnow()
    return anterior


def _aplica_detalhes(session: Session, cfg: Config, fetched: dict[str, dict],
                     drop_threshold: float, works: list[PriceDropWork]) -> int:
    """Aplica os detalhes buscados e devolve quantas quedas eles revelaram.

    O detalhe traz o preco de dentro do anuncio, que as vezes ja caiu enquanto
    a pagina da busca ainda mostra o antigo. Ate a T1.22 esse caminho so
    gravava o `PricePoint` e calava: o re-detalhe semanal (`rebuscar`) so pega
    anuncio ativo e, por definicao, ja com retrato, ou seja, exatamente quem
    teria realertado de graca.
    """
    quedas = 0
    for listing_id, det in fetched.items():
        listing = session.get(Listing, listing_id)
        envio_anterior = listing.shipping
        anterior = apply_detail(listing, det)
        if (envio_anterior is not True and listing.shipping is True
                and not _tem_veredito(session, listing.id)):
            enfileirar_analise(session, listing, "new")
        if anterior is not None:
            session.add(PricePoint(listing_id=listing.id, price=listing.price))
            quedas += queda_de_preco(session, cfg, listing, anterior,
                                     drop_threshold, works)
    return quedas


def _detalhe_vencido(listing: Listing, agora: datetime) -> bool:
    """O detalhe deste anuncio ativo ja passou da validade?"""
    return (listing.status == "active" and not listing.discarded
            and listing.detail_fetched_at is not None
            and listing.detail_fetched_at < agora - timedelta(days=REDETALHE_DIAS))


def _fetch_detail_safe(client, listing_id: str) -> dict | None:
    try:
        return client.item_detail(listing_id)
    except WallapopBlocked:
        raise
    except WallapopError:
        return None


def _busca_e_aplica_detalhes(sf, client, cfg: Config, ids: list[str],
                             drop_threshold: float, heartbeat) -> int:
    """Um detalhe por vez, cada um na propria transacao.

    A IA (outro laco) ve o detalhe assim que ele chega, e um bloqueio no meio
    nao joga fora o que ja veio: WallapopBlocked sobe depois de gravado tudo
    que chegou antes dele. Devolve quantas quedas de preco os detalhes
    revelaram. Batida POR DETALHE: com a API lenta, 20 detalhes sozinhos
    passam dos 600 s do watchdog.
    """
    quedas = 0
    for listing_id in ids:
        det = _fetch_detail_safe(client, listing_id)
        _bate(heartbeat)
        if det is None:
            continue
        works: list[PriceDropWork] = []
        with sf() as s:
            quedas += _aplica_detalhes(
                s, cfg, {listing_id: det}, drop_threshold, works)
            s.commit()
        quedas += finish_price_drops(sf, cfg, works)
    return quedas


def run_baseline(sf, client, search_id: int, cfg: Config,
                 heartbeat=None) -> SweepResult:
    """Varre o acervo em silencio e SO fecha quando chega ao fim de verdade.

    `baseline_done` incondicional era uma armadilha depois que o orcamento
    passou a encolher `max_pages`: a baseline "terminava" com uma pagina, e a
    varredura completa seguinte descobria o resto do acervo como anuncio
    CRIADO, ou seja, enxurrada de alerta de anuncio velho. Truncada, ela guarda
    o cursor (o mesmo campo da completa, que nao esta em uso enquanto a
    baseline nao fechou) e retoma no proximo ciclo.
    """
    agora = utcnow()
    with sf() as s:
        search = s.get(Search, search_id)
        params = _params_da_busca(search, incremental=False)
        next_page, inicio, lidas_antes = _cursor_gravado(s, search, agora)
        s.commit()
    result = SweepResult()
    retomada = next_page is not None
    while result.pages < cfg.max_pages:
        items, next_page = client.search_page(params, next_page)
        result.pages += 1
        vinculos_para_notificar: list[str] = []
        with sf() as s:
            search = s.get(Search, search_id)
            if result.pages == 1 and not retomada:
                _registra_total_remoto(search, next_page)
            processa_acervo = not search.notify_enabled or search.notify_backlog
            trigger = ("sensor_baseline" if not search.notify_enabled else "new")
            for it in items:
                listing, criado, _prev, vinculo_novo = upsert_listing(
                    s, search, it,
                    enqueue_analysis=processa_acervo,
                    analysis_trigger=trigger,
                    baseline_origin=True)
                result.new += int(criado)
                if processa_acervo:
                    if has_analysis(s, listing.id):
                        if vinculo_novo:
                            # Acervo ja retratado por OUTRA busca: aplica o
                            # proprio corte ao veredito existente em vez de
                            # deixar o vinculo novo silencioso (mesmo padrao
                            # de `run_incremental`/`run_full_sweep`).
                            vinculos_para_notificar.append(listing.id)
                    else:
                        enfileirar_analise(s, listing, trigger)
            # Fim e a falta de `next_page`, e nao a pagina vazia: com
            # `distance_in_km` a API devolve pagina vazia no meio.
            if not next_page:
                result.completed = True
                search.baseline_done = True
                search.full_sweep_cursor = None
            else:
                _grava_cursor(search, next_page, inicio,
                              lidas_antes + result.pages)
            s.commit()
        _notifica_vinculos_existentes(
            sf, search_id, vinculos_para_notificar)
        _bate(heartbeat)
        if result.completed:
            break
    return result


def _notifica_vinculos_existentes(sf, search_id: int,
                                  listing_ids: list[str]) -> None:
    """Enfileira alertas do vinculo; a fila persistida completa o vendedor."""
    if not listing_ids:
        return
    for listing_id in dict.fromkeys(listing_ids):
        notificar_vinculo_novo(sf, listing_id, search_id)


def run_incremental(sf, client, search_id: int, cfg: Config,
                    heartbeat=None) -> list[str]:
    """Le o topo do feed em TODA volta; a continuacao entra so quando sobra.

    O topo e o alerta e nunca espera. Atras dele fica uma pilha de horizontes
    (a pagina onde uma rajada de novidade ficou por ler, mais nova primeiro):
    cada volta com folga de teto drena uma pagina do horizonte mais novo. A
    rajada de agora nao descarta o horizonte de uma rajada anterior, empilha.
    """
    agora = utcnow()
    with sf() as s:
        search = s.get(Search, search_id)
        params = _params_da_busca(search, incremental=True)
        drop_threshold = search.price_drop_pct
        horizontes = _horizontes_incrementais(search, agora)
    new_ids: list[str] = []
    known_streak = 0
    details_left = cfg.detail_budget_per_cycle
    pages = 0
    origem = "topo"
    while pages < cfg.max_pages:
        token_lido = horizontes[0]["token"] if origem == "continuacao" else None
        items, next_page = client.search_page(params, token_lido)
        pages += 1
        to_fetch: list[str] = []
        vinculos_para_notificar: list[str] = []
        reavaliar_ids: list[str] = []
        works: list[PriceDropWork] = []
        topo_encerrado = False
        novos_na_pagina = 0
        with sf() as s:
            search = s.get(Search, search_id)
            for it in items:
                listing, criado, prev_price, vinculo_novo = upsert_listing(
                    s, search, it, reavaliar=reavaliar_ids)
                if not criado:
                    # A queda vista aqui vale tanto quanto a que a completa ve,
                    # e chega antes: a incremental roda a cada ~30 min, a
                    # completa uma vez ao dia, e o combo bump+rebaja (o padrao
                    # mais comum do Wallapop) passa primeiro por este laco.
                    queda_de_preco(s, cfg, listing, prev_price, drop_threshold,
                                   works)
                if vinculo_novo:
                    # Novo para esta busca, mesmo que o anuncio ja fosse
                    # conhecido por outra: o streak recomeca aqui.
                    known_streak = 0
                    novos_na_pagina += 1
                    new_ids.append(listing.id)
                    if criado:
                        # A fila decide ANTES do detalhe: quem nasce fora do
                        # escopo do perfil, ou com preco simbolico, nao gasta a
                        # requisicao que e o recurso escasso.
                        analysis = enfileirar_analise(s, listing, "new")
                        if details_left > 0 and vale_o_detalhe(s, listing,
                                                               analysis):
                            details_left -= 1
                            to_fetch.append(listing.id)
                    else:
                        # Anuncio ja analisado por outra busca: esta avalia o
                        # proprio min_score sobre o veredito que ja existe. A
                        # mensagem aguarda o vendedor na fila persistida.
                        vinculos_para_notificar.append(listing.id)
                elif not it["bumped"]:
                    known_streak += 1
                    if (origem == "topo"
                            and known_streak >= _STOP_AFTER_KNOWN):
                        topo_encerrado = True
            if origem == "continuacao":
                if next_page:
                    horizontes[0]["token"] = next_page
                else:
                    horizontes.pop(0)
            # Topo aberto so por destaques (bump) com horizonte pendente
            # nao empilha: nao ha novidade nova atras dele para ler.
            elif (not topo_encerrado and next_page
                  and (not horizontes or novos_na_pagina > 0)):
                horizontes.insert(0, {"token": next_page,
                                          "desde": utcnow().isoformat()})
            if len(horizontes) > MAX_HORIZONTES_INCREMENTAIS:
                log.info("busca %s: %d horizontes pendentes, o mais velho sai "
                         "(a completa do dia cobre)", search_id,
                         len(horizontes))
            _grava_horizontes_incrementais(search, horizontes)
            search.last_incremental_at = utcnow()
            s.commit()
        del horizontes[MAX_HORIZONTES_INCREMENTAIS:]
        finish_price_drops(sf, cfg, works)
        # Vinculos ANTES dos detalhes: um bloqueio no meio dos detalhes sobe
        # como excecao, e o alerta de vinculo novo ja nao pode se perder.
        _notifica_vinculos_existentes(
            sf, search_id, vinculos_para_notificar)
        for listing_id in dict.fromkeys(reavaliar_ids):
            reavaliar_anuncio(sf, listing_id)
        _busca_e_aplica_detalhes(sf, client, cfg, to_fetch, drop_threshold,
                                 heartbeat)
        _bate(heartbeat)
        if not horizontes:
            break
        origem = "continuacao"
    return new_ids


# Quantas rajadas de novidade a incremental guarda para drenar depois. Alem
# disso o mais velho sai: o que ele ainda esconde a varredura completa do dia
# encontra.
MAX_HORIZONTES_INCREMENTAIS = 3


def _horizontes_incrementais(search: Search, agora: datetime) -> list[dict]:
    """Pilha de horizontes pendentes (mais novo primeiro), tolerando lixo.

    Formato novo: {"horizontes": [{"token", "desde"}, ...]}. Formato antigo
    ({"token", "proxima_origem"}) vira um horizonte so. Token de paginacao
    vence, entao horizonte com mais de VALIDADE_DO_CURSOR_H e descartado.
    """
    if not search.incremental_sweep_cursor:
        return []
    try:
        dados = json.loads(search.incremental_sweep_cursor)
        if "horizontes" in dados:
            brutos = dados["horizontes"]
        elif dados.get("token"):
            brutos = [{"token": dados["token"], "desde": agora.isoformat()}]
        else:
            return []
        limite = agora - timedelta(hours=VALIDADE_DO_CURSOR_H)
        horizontes = []
        for h in brutos:
            if h.get("token") and datetime.fromisoformat(h["desde"]) >= limite:
                horizontes.append({"token": h["token"], "desde": h["desde"]})
    except (ValueError, TypeError, KeyError, AttributeError):
        return []
    return horizontes[:MAX_HORIZONTES_INCREMENTAIS]


def _grava_horizontes_incrementais(search: Search,
                                   horizontes: list[dict]) -> None:
    if not horizontes:
        search.incremental_sweep_cursor = None
        return
    search.incremental_sweep_cursor = json.dumps(
        {"horizontes": horizontes[:MAX_HORIZONTES_INCREMENTAIS]})


def _coberto_por_busca_ativa(session: Session, listing_id: str) -> bool:
    """True enquanto alguma busca ativa ainda enxerga o anuncio.

    O anuncio e global, entao so vira "gone" quando nenhuma busca ativa que o
    vincula o enxerga na varredura completa dela: para cada uma, ou ela nunca
    varreu tudo, ou viu o anuncio depois do inicio da ultima varredura
    completa (numa varredura ou numa incremental posterior). Buscas pausadas e
    arquivadas nao contam, elas nao varrem nada.

    Varredura truncada NAO carimba last_full_sweep_at (T1.17): ela nao leu as
    paginas do fim, entao nao pode provar cobertura do que estava la. Enquanto
    ela nao termina, esta busca continua respondendo "ainda nao varri tudo" e
    segura o `gone`, que e a resposta correta.
    """
    linhas = session.execute(
        select(ListingSearch.last_seen_at, Search.last_full_sweep_at)
        .join(Search, Search.id == ListingSearch.search_id)
        .where(ListingSearch.listing_id == listing_id,
               Search.active.is_(True), Search.archived.is_(False))).all()
    return any(varredura is None or varredura <= visto
               for visto, varredura in linhas)


def _cursor_gravado(session: Session, search: Search,
                    agora: datetime) -> tuple[str | None, datetime, int]:
    """Le a varredura pela metade desta busca: (token, inicio, paginas ja lidas).

    Sem cursor valido devolve (None, agora, 0), que e "comeca do topo agora".
    O `inicio` guardado e o que preserva a prova de cobertura entre as partes:
    a parte final carimbaria a propria hora, e tudo que a parte anterior viu
    ficaria com `last_seen_at` mais velho que o carimbo, ou seja, anuncio vivo
    da primeira pagina morrendo por causa da retomada.

    Descartar por IDADE avisa ops, e nao so o log: uma busca cuja volta completa
    precisa de mais orcamento do que cabe em 24 h fica relendo a cabeca do
    catalogo para sempre, sem nunca carimbar e sem nunca marcar `gone`,
    consumindo teto a cada hora. E uma falha que se esconde bem, porque cada
    ciclo isolado parece saudavel; sem aviso, ela dura meses.
    """
    if not search.full_sweep_cursor:
        return None, agora, 0
    try:
        dados = json.loads(search.full_sweep_cursor)
        inicio = datetime.fromisoformat(dados["inicio"])
        token = dados.get("token")
    except (ValueError, TypeError, KeyError):
        log.warning("cursor de varredura ilegivel na busca %s, recomecando",
                    search.id)
        return None, agora, 0
    if not token:
        return None, agora, 0
    if inicio < agora - timedelta(hours=VALIDADE_DO_CURSOR_H):
        paginas = int(dados.get("paginas") or 0)
        log.warning("cursor da busca %s tem mais de %dh (%d paginas lidas), "
                    "recomecando do topo", search.id, VALIDADE_DO_CURSOR_H,
                    paginas)
        notify_ops(session,
                   f"A varredura completa de \"{search.name}\" passou de "
                   f"{VALIDADE_DO_CURSOR_H}h sem terminar ({paginas} paginas "
                   f"lidas) e esta recomecando do topo. Enquanto isso ela nao "
                   f"marca anuncio vendido. Convem aumentar o teto de paginas "
                   f"ou estreitar a busca.")
        return None, agora, 0
    return token, inicio, int(dados.get("paginas") or 0)


def _grava_cursor(search: Search, token: str | None, inicio: datetime,
                  paginas: int) -> None:
    search.full_sweep_cursor = json.dumps(
        {"token": token, "inicio": inicio.isoformat(), "paginas": paginas})


def run_full_sweep(sf, client, search_id: int, cfg: Config,
                   heartbeat=None) -> SweepResult:
    agora = utcnow()
    with sf() as s:
        search = s.get(Search, search_id)
        params = _params_da_busca(search, incremental=False)
        drop_threshold = search.price_drop_pct
        # O carimbo da varredura e a hora em que ela comecou: o vinculo visto
        # durante a varredura fica com last_seen_at posterior a ele, e e essa
        # ordem que prova que a busca ainda enxerga o anuncio. Numa retomada,
        # esse carimbo e o da PRIMEIRA parte, e vem do cursor.
        next_page, inicio, lidas_antes = _cursor_gravado(s, search, agora)
        s.commit()
    result = SweepResult()
    seen: set[str] = set()
    details_left = cfg.detail_budget_per_cycle
    retomada = next_page is not None
    while result.pages < cfg.max_pages:
        items, next_page = client.search_page(params, next_page)
        result.pages += 1
        to_fetch: list[str] = []
        vinculos_para_notificar: list[str] = []
        rebuscar: list[str] = []
        reavaliar_ids: list[str] = []
        works: list[PriceDropWork] = []
        with sf() as s:
            search = s.get(Search, search_id)
            if result.pages == 1 and not retomada:
                _registra_total_remoto(search, next_page)
            for it in items:
                listing, criado, prev_price, vinculo_novo = upsert_listing(
                    s, search, it, reavaliar=reavaliar_ids)
                seen.add(listing.id)
                if criado:
                    result.new += 1
                    analysis = enfileirar_analise(s, listing, "new")
                    if details_left > 0 and vale_o_detalhe(s, listing, analysis):
                        details_left -= 1
                        to_fetch.append(listing.id)
                    continue
                if _detalhe_vencido(listing, agora):
                    # Candidato a re-busca, mas na FILA DE TRAS: o anuncio novo
                    # e o que pode virar alerta hoje, e o orcamento e dele
                    # primeiro. So o que sobrar atualiza contadores e preco.
                    rebuscar.append(listing.id)
                if vinculo_novo:
                    result.new += 1
                    vinculos_para_notificar.append(listing.id)
                # Anuncio que JA tem retrato: a queda repontua sem nova
                # extracao e realerta reutilizando a linha existente (T1.16). Sem retrato nenhum
                # (ex: veio de baseline silencioso), cai no caminho de extracao.
                result.drops += queda_de_preco(s, cfg, listing, prev_price,
                                               drop_threshold, works)
            # O que sobrou do orcamento vai para os detalhes vencidos.
            for listing_id in rebuscar[:max(0, details_left)]:
                details_left -= 1
                to_fetch.append(listing_id)
            s.commit()
        result.drops += finish_price_drops(sf, cfg, works)
        # Vinculos ANTES dos detalhes (ver run_incremental).
        _notifica_vinculos_existentes(
            sf, search_id, vinculos_para_notificar)
        for listing_id in dict.fromkeys(reavaliar_ids):
            reavaliar_anuncio(sf, listing_id)
        result.drops += _busca_e_aplica_detalhes(
            sf, client, cfg, to_fetch, drop_threshold, heartbeat)
        with sf() as s:
            # Pagina vazia com `next_page` NAO e o fim (ver a baseline): fechar
            # aqui marcaria como vendido o que esta nas paginas seguintes.
            if not next_page:
                result.completed = True
            # O cursor e gravado A CADA PAGINA: interrompida no meio (bloqueio,
            # watchdog, restart), a proxima execucao retoma daqui em vez de
            # gastar de novo as paginas que ja leu.
            search = s.get(Search, search_id)
            if result.completed:
                search.full_sweep_cursor = None
            else:
                _grava_cursor(search, next_page, inicio,
                              lidas_antes + result.pages)
            s.commit()
        _bate(heartbeat)
        if result.completed:
            break
    with sf() as s:
        search = s.get(Search, search_id)
        if result.completed:
            # DOIS carimbos, e eles medem coisas diferentes. O de COBERTURA e o
            # inicio: e ele que prova que esta busca varreu tudo e nao encontrou
            # o anuncio, e ele vai antes da conta do "gone". O de AGENDA e o
            # fim: a volta retomada que atravessa a meia-noite terminaria
            # carimbando "ontem" e sairia de novo no mesmo dia. Truncada nao
            # carimba nenhum dos dois, porque nao leu o fim e nao prova nada.
            search.last_full_sweep_at = inicio
            search.full_sweep_done_at = utcnow()
            vinculados = set(s.execute(
                select(ListingSearch.listing_id)
                .join(Listing, Listing.id == ListingSearch.listing_id)
                .where(ListingSearch.search_id == search_id,
                       Listing.status == "active")).scalars())
            for listing_id in vinculados - seen:
                if _coberto_por_busca_ativa(s, listing_id):
                    continue
                s.get(Listing, listing_id).status = "gone"
                result.gone += 1
        s.commit()
    return result
