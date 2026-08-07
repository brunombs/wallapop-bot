"""Varreduras: baseline silenciosa, incremental (para no conhecido) e completa diaria."""
from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.ai.analyze import handle_price_drop, notificar_vinculo_novo
from app.config import Config
from app.db import utcnow
from app.models import Analysis, Listing, ListingSearch, PricePoint, Search
from app.products import get_profile
from app.wallapop.client import WallapopBlocked, WallapopError
from app.wallapop.urlmap import params_for_sweep

_STOP_AFTER_KNOWN = 5


@dataclass
class SweepResult:
    pages: int = 0
    new: int = 0
    drops: int = 0
    gone: int = 0
    completed: bool = False


def _posted_at(ms: int | None) -> datetime | None:
    if not ms:
        return None
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).replace(tzinfo=None)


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
    profile_key = profile_key_do_anuncio(session, listing.id)
    fora = get_profile(profile_key).out_of_scope(listing.title)
    analysis = Analysis(listing_id=listing.id, trigger=trigger,
                        price_at=listing.price, profile_key=profile_key,
                        status="skipped" if fora else "pending",
                        verdict="fora do escopo do perfil" if fora else "")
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
    if analysis is None or analysis.status == "skipped":
        return False
    perfil = get_profile(analysis.profile_key)
    return listing.price >= perfil.ref_price_floor_eur


def _garante_vinculo(session: Session, listing_id: str, search_id: int) -> bool:
    """Registra o par (anuncio, busca), devolvendo True quando ele acabou de nascer."""
    vinculo = session.get(ListingSearch, (listing_id, search_id))
    if vinculo is None:
        session.add(ListingSearch(listing_id=listing_id, search_id=search_id))
        return True
    vinculo.last_seen_at = utcnow()
    return False


def upsert_listing(session: Session, search: Search,
                   item: dict) -> tuple[Listing, bool, float | None, bool]:
    """Grava o anuncio (global) e o vinculo com a busca que o viu.

    Devolve (anuncio, anuncio_novo, preco_anterior, vinculo_novo). O anuncio e
    procurado pelo id global: quando ele ja existe por causa de outra busca,
    anuncio_novo e falso mas vinculo_novo e verdadeiro, e e esse quarto valor
    que destrava o alerta na busca que acabou de cobri-lo.
    """
    listing = session.get(Listing, item["id"])
    criado = listing is None
    prev_price: float | None = None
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
        if round(listing.price, 2) != round(item["price"], 2):
            prev_price = listing.price
            listing.price = item["price"]
            session.add(PricePoint(listing_id=listing.id, price=item["price"]))
        listing.title = item["title"]
        listing.reserved = item["reserved"]
        # Envio e reavaliado a cada varredura (o vendedor pode liga-lo ou
        # desliga-lo depois de publicar, e valores gravados por leitura antiga
        # do campo so se corrigem aqui).
        listing.shipping = _envio(listing.shipping, item["shipping"])
        listing.last_seen_at = utcnow()
        if listing.status == "gone":
            listing.status = "active"
    vinculo_novo = _garante_vinculo(session, listing.id, search.id)
    return listing, criado, prev_price, vinculo_novo


def apply_detail(listing: Listing, detail: dict) -> None:
    if detail.get("description"):
        listing.description = detail["description"]
    listing.attrs = json.dumps(detail["attrs"], ensure_ascii=False)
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


def _fetch_detail_safe(client, listing_id: str) -> dict | None:
    try:
        return client.item_detail(listing_id)
    except WallapopBlocked:
        raise
    except WallapopError:
        return None


def run_baseline(sf, client, search_id: int, cfg: Config) -> SweepResult:
    with sf() as s:
        search = s.get(Search, search_id)
        params = params_for_sweep(json.loads(search.api_params), incremental=False)
    result = SweepResult()
    next_page = None
    while result.pages < cfg.max_pages:
        items, next_page = client.search_page(params, next_page)
        result.pages += 1
        with sf() as s:
            search = s.get(Search, search_id)
            for it in items:
                _listing, criado, _prev, _vinculo = upsert_listing(s, search, it)
                result.new += int(criado)
            s.commit()
        if not items or not next_page:
            result.completed = True
            break
    with sf() as s:
        s.get(Search, search_id).baseline_done = True
        s.commit()
    return result


def run_incremental(sf, client, search_id: int, cfg: Config) -> list[str]:
    with sf() as s:
        search = s.get(Search, search_id)
        params = params_for_sweep(json.loads(search.api_params), incremental=True)
    new_ids: list[str] = []
    known_streak = 0
    details_left = cfg.detail_budget_per_cycle
    next_page = None
    pages = 0
    while pages < cfg.max_pages and known_streak < _STOP_AFTER_KNOWN:
        items, next_page = client.search_page(params, next_page)
        pages += 1
        to_fetch: list[str] = []
        with sf() as s:
            search = s.get(Search, search_id)
            for it in items:
                listing, criado, _prev, vinculo_novo = upsert_listing(s, search, it)
                if vinculo_novo:
                    # Novo para esta busca, mesmo que o anuncio ja fosse
                    # conhecido por outra: o streak recomeca aqui.
                    known_streak = 0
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
                        # proprio min_score sobre o veredito que ja existe.
                        notificar_vinculo_novo(s, listing, search)
                elif not it["bumped"]:
                    known_streak += 1
                    if known_streak >= _STOP_AFTER_KNOWN:
                        break
            search.last_incremental_at = utcnow()
            s.commit()
        fetched: dict[str, dict] = {}
        for listing_id in to_fetch:
            det = _fetch_detail_safe(client, listing_id)
            if det is not None:
                fetched[listing_id] = det
        if fetched:
            with sf() as s:
                for listing_id, det in fetched.items():
                    apply_detail(s.get(Listing, listing_id), det)
                s.commit()
        if not items or not next_page:
            break
    return new_ids


def _coberto_por_busca_ativa(session: Session, listing_id: str) -> bool:
    """True enquanto alguma busca ativa ainda enxerga o anuncio.

    O anuncio e global, entao so vira "gone" quando nenhuma busca ativa que o
    vincula o enxerga na varredura completa dela: para cada uma, ou ela nunca
    varreu tudo, ou viu o anuncio depois do inicio da ultima varredura
    completa (numa varredura ou numa incremental posterior). Buscas pausadas e
    arquivadas nao contam, elas nao varrem nada.

    Uma varredura truncada tambem carimba last_full_sweep_at, entao ela nao
    prova cobertura do que ficou nas paginas que nao foram lidas; o anuncio
    pode virar "gone" cedo demais e volta a "active" assim que for visto de
    novo, que e o mesmo remendo que o campo status ja tinha.
    """
    linhas = session.execute(
        select(ListingSearch.last_seen_at, Search.last_full_sweep_at)
        .join(Search, Search.id == ListingSearch.search_id)
        .where(ListingSearch.listing_id == listing_id,
               Search.active.is_(True), Search.archived.is_(False))).all()
    return any(varredura is None or varredura <= visto
               for visto, varredura in linhas)


def run_full_sweep(sf, client, search_id: int, cfg: Config) -> SweepResult:
    with sf() as s:
        search = s.get(Search, search_id)
        params = params_for_sweep(json.loads(search.api_params), incremental=False)
        drop_threshold = search.price_drop_pct
    result = SweepResult()
    seen: set[str] = set()
    details_left = cfg.detail_budget_per_cycle
    next_page = None
    # O carimbo da varredura e a hora em que ela comecou: o vinculo visto
    # durante a varredura fica com last_seen_at posterior a ele, e e essa
    # ordem que prova que a busca ainda enxerga o anuncio.
    inicio = utcnow()
    while result.pages < cfg.max_pages:
        items, next_page = client.search_page(params, next_page)
        result.pages += 1
        to_fetch: list[str] = []
        with sf() as s:
            search = s.get(Search, search_id)
            for it in items:
                listing, criado, prev_price, vinculo_novo = upsert_listing(
                    s, search, it)
                seen.add(listing.id)
                if criado:
                    result.new += 1
                    analysis = enfileirar_analise(s, listing, "new")
                    if details_left > 0 and vale_o_detalhe(s, listing, analysis):
                        details_left -= 1
                        to_fetch.append(listing.id)
                    continue
                if vinculo_novo:
                    result.new += 1
                    notificar_vinculo_novo(s, listing, search)
                if prev_price and listing.price < prev_price:
                    # Anuncio que JA tem retrato: a queda repontua de graca e
                    # realerta reutilizando a linha existente (T1.16), sem
                    # gastar IA de novo. `None` e o anuncio que ainda nao foi
                    # extraido nenhuma vez (ex: veio de um baseline silencioso):
                    # esse cai no caminho velho, caro, de baixo.
                    handled = handle_price_drop(s, cfg, listing, prev_price)
                    if handled is not None:
                        result.drops += handled
                    else:
                        drop_pct = (100 * (prev_price - listing.price)
                                   / prev_price)
                        if (drop_pct >= drop_threshold
                                and enfileirar_analise(s, listing, "price_drop")):
                            result.drops += 1
            s.commit()
        fetched: dict[str, dict] = {}
        for listing_id in to_fetch:
            det = _fetch_detail_safe(client, listing_id)
            if det is not None:
                fetched[listing_id] = det
        if fetched:
            with sf() as s:
                for listing_id, det in fetched.items():
                    apply_detail(s.get(Listing, listing_id), det)
                s.commit()
        if not items or not next_page:
            result.completed = True
            break
    with sf() as s:
        search = s.get(Search, search_id)
        # O carimbo vai antes da conta do "gone": e ele que prova que esta
        # busca acabou de varrer tudo e nao encontrou o anuncio.
        search.last_full_sweep_at = inicio
        if result.completed:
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
