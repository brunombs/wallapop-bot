"""Rotas do dashboard. Todas sincronas (FastAPI roda em threadpool)."""
from __future__ import annotations

import json
import logging
import time
from collections import Counter
from datetime import datetime
from pathlib import Path
from urllib.parse import quote

from fastapi import APIRouter, Form, HTTPException, Request
from fastapi.responses import RedirectResponse
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel
from sqlalchemy import delete, func, select, update

from app import espaco, limites
from app.ai.extract import SEM_MOTIVO_DECLARADO, sanitize_for_prompt
from app.ai.portao import no_alvo
from app.config_dinamica import config_efetiva, origens
from app.db import utcnow
from app.models import (
    Analysis,
    CustomProfile,
    Listing,
    ListingSearch,
    Notification,
    PricePoint,
    ProfileOverride,
    Search,
)
from app.products import all_profiles, get_profile, perfis_de_codigo
from app.products import overrides
from app.products.declarativo import key_invalida, mapa_de_sinonimos, tokens
from app.settings_store import get_setting, set_setting, set_settings
from app.telegram import (
    _topico_de_setting,
    defeitos_extraidos,
    resolve_route,
    send_test,
)
from app.telegram_topicos import chat_e_forum, criar_topico, fechar_topico
from app.wallapop.client import WallapopClient, WallapopError
from app.wallapop.urlmap import params_for_sweep, search_url_to_params
from app.worker import run_backup, watchdog_stale

router = APIRouter()
templates = Jinja2Templates(directory=str(Path(__file__).parent / "templates"))

log = logging.getLogger(__name__)

# rotulo em pt-BR para cada procedencia que `app.config_dinamica.origens` devolve
ROTULOS_ORIGEM = {
    "painel": "salvo aqui",
    "env": "vem do .env",
    "padrao": "padrao do codigo",
    None: "nao definido",
}

# intervalo minimo entre dois testes de IA de verdade (o teste gasta cota)
IA_TEST_COOLDOWN_S = 60.0

# Lote lido do banco antes do filtro do portao. O corte NAO cabe em SQL: ele
# mistura lista de variantes (padroes com curinga), teto, margem e score, e
# reescrever isso em SQL seria a SEGUNDA COPIA da regra — o defeito que a spec
# dos alvos de compra existe para matar. Entao a consulta traz um lote generoso
# e o filtro e Python, com a MESMA funcao que o worker usa.
REVISAO_LOTE = 2000
REVISAO_TETO = 200


def _sf(request: Request):
    return request.app.state.sf


def _redirect(url: str, msg: str) -> RedirectResponse:
    return RedirectResponse(f"{url}?msg={quote(msg)}", status_code=303)


@router.get("/health")
def health(request: Request):
    worker = request.app.state.worker
    now = utcnow()
    stale = None
    if worker is not None and worker.last_loop_at is not None:
        stale = int((now - worker.last_loop_at).total_seconds())
    worker_alive = bool(worker is not None and worker.is_alive())
    worker_stale = bool(worker is not None and
                        watchdog_stale(worker.last_loop_at, now))
    return {"ok": worker_alive and not worker_stale,
            "worker_alive": worker_alive,
            "seconds_since_last_loop": stale}


@router.get("/")
def root():
    return RedirectResponse("/searches", status_code=303)


def _pool_atual(request: Request, cfg=None):
    """O pool de IA em uso agora, resolvido na hora.

    O pool do startup congela a cadeia de modelos: depois que o painel troca
    uma chave, o worker recompoe o dele e quem guardou o antigo passa a mostrar
    modelos que ninguem mais chama. Por isso a ordem e worker primeiro.
    """
    worker = request.app.state.worker
    if worker is not None:
        return worker.pool
    if request.app.state.pool is not None:
        return request.app.state.pool
    from app.ai.providers import pool_efetivo

    return pool_efetivo(_sf(request), cfg or request.app.state.cfg)


def _client(request: Request):
    """O cliente da previa do cadastro, na MESMA fila do worker.

    Antes, a previa criava um cliente com o espacamento dele proprio e furava o
    do worker: os dois batiam no Wallapop ao mesmo tempo, cada um convencido de
    estar respeitando o intervalo.
    """
    factory = request.app.state.client_factory
    if factory is not None:
        return factory()
    return WallapopClient(request.app.state.cfg,
                          gate=request.app.state.gate)


def _profile_key_valida(key: str) -> bool:
    """A chave veio de um `<select>` populado por `all_profiles()`, mas o
    formulario chega por POST como qualquer outro texto: confere de novo do
    lado do servidor, mesmo padrao de `_perfil_ou_404` da OLX."""
    return get_profile(key).key == key


def _teto_do_form(valor: str) -> int | None:
    """Campo em branco -> NULL (sem teto: so o score decide, como hoje).

    Vazio e NULL sao a mesma coisa aqui de proposito, e `0` NAO e vazio: teto
    zero significa "nada passa pelo preco", e quem digita 0 quer isso. Valor
    ilegivel LEVANTA em vez de virar None em silencio — teto que o dono digitou
    e o bot ignorou seria o pior desfecho possivel deste campo.
    """
    v = (valor or "").strip().replace(",", ".")
    if not v:
        return None
    return max(int(float(v)), 0)   # ValueError sobe para quem chamou


@router.get("/searches")
def searches_page(request: Request, msg: str = ""):
    with _sf(request)() as s:
        searches = s.execute(select(Search).where(Search.archived.is_(False))
                             .order_by(Search.created_at)).scalars().all()
    return templates.TemplateResponse(
        request=request, name="searches.html",
        context={"msg": msg, "searches": searches, "perfis": all_profiles()})


def _abrir_topico_da_busca(sf, search_id: int) -> int | None:
    """Cria o tópico do fórum para esta busca, se der.

    O que ela garante é ESTREITO, e a promessa larga de "nunca levanta" era
    mentira: só as chamadas de REDE estão dentro do `try` (o `chat_e_forum` e
    o `criar_topico`), porque são elas as que falham por rotina — bot sem o
    direito de gerenciar tópicos, rede fora, grupo comum. Um erro de BANCO na
    segunda sessão (a que grava o tópico de volta) sobe daqui para quem
    chamou, e `create_search` não tem try/except: o dono veria um 500 numa
    busca que FOI criada. É pouco provável e não foi consertado aqui; o que
    esta linha faz é parar de prometer o que a função não cumpre.

    A ORDEM aqui é obrigatória: lê o que precisa numa sessão, FECHA a sessão,
    chama o Telegram, e só então abre outra sessão para gravar. Chamada de rede
    dentro de transação aberta segura lock do banco enquanto o Telegram demora,
    e um cadastro passa a poder travar o resto do bot.

    Falhar é rotina, não erro: bot sem o direito de gerenciar tópicos, rede
    fora, grupo comum. Em todos, a busca nasce sem tópico e fala na raiz do
    grupo — visível, inofensivo e consertável com um clique no botão "criar
    topico" da lista.
    """
    with sf() as s:
        search = s.get(Search, search_id)
        # `is not None`, e NÃO `if search.telegram_topic_id:`. Os três estados
        # da coluna são distintos e só um deles autoriza criar tópico:
        #   NULL → "não escolhi": herda o global, e é a ÚNICA condição que
        #          autoriza a criação automática;
        #   0    → "raiz do grupo", dito de propósito — criar um tópico aqui
        #          desfaria em silêncio a escolha explícita do dono;
        #   N    → já tem tópico, nada a fazer.
        # Por truthiness, o 0 cairia junto com o NULL e ganharia um tópico que
        # ninguém pediu. Foi exatamente esse `or` que produziu o defeito no
        # projeto irmão (scrapper-olx-ai, correção 9314caa).
        if search is None or search.telegram_topic_id is not None:
            return None
        # Sensor nunca notifica (ADR 0006): um tópico dele seria um tópico
        # eternamente vazio no fórum.
        if not search.notify_enabled:
            return None
        token = get_setting(s, "telegram_token")
        chat, _topico = resolve_route(s, search)
        nome = search.name
    if not (token and chat):
        return None
    try:
        if not chat_e_forum(token, chat):
            return None
        topico = criar_topico(token, chat, nome)
    except Exception:
        log.exception("Falha ao abrir o topico da busca %s", search_id)
        return None
    if not topico:
        return None
    with sf() as s:
        search = s.get(Search, search_id)
        # `is None` pelo mesmo motivo da guarda de entrada: entre a leitura e
        # esta gravação o dono pode ter escolhido a raiz (0) pelo painel, e
        # truthiness sobrescreveria essa escolha com o tópico recém-criado.
        if search is not None and search.telegram_topic_id is None:
            search.telegram_topic_id = topico
            s.commit()
    return topico


@router.post("/searches")
def create_search(request: Request, name: str = Form(...), url: str = Form(...),
                  chat_id: str = Form(...), min_score: int = Form(70),
                  interval_minutes: int = Form(5), price_drop_pct: int = Form(10),
                  profile_key: str = Form("generico"),
                  teto_eur: str = Form(""), margem_pct: int = Form(25),
                  variantes_permitidas: str = Form(""),
                  exige_envio: bool = Form(True),
                  bloquear_vendedor_suspeito: bool = Form(False),
                  sensor: bool = Form(False), notify_backlog: bool = Form(False)):
    if not _profile_key_valida(profile_key):
        return _redirect("/searches", f"Tipo de produto desconhecido: {profile_key}")
    if not 0 <= margem_pct <= 100:
        return _redirect("/searches",
                         f"Margem invalida: {margem_pct} (use 0 a 100)")
    try:
        teto = _teto_do_form(teto_eur)
    except ValueError:
        return _redirect("/searches", f"Teto invalido: {teto_eur}")
    with _sf(request)() as s:
        # o centro regional que vale (painel por cima do .env) entra nos
        # api_params gravados, entao toda varredura desta busca sai com ele
        cfg = config_efetiva(s, request.app.state.cfg)
    try:
        params = search_url_to_params(url, cfg=cfg)
        items, _token = _client(request).search_page(
            params_for_sweep(params, incremental=True))
    except (ValueError, WallapopError) as exc:
        return _redirect("/searches", f"Erro: {exc}")
    with _sf(request)() as s:
        busca = Search(name=name.strip(), url=url.strip(),
                       api_params=json.dumps(params, ensure_ascii=False),
                       chat_id=chat_id.strip(),
                       min_score=min(max(min_score, 0), 100),
                       interval_minutes=min(max(interval_minutes, 1), 525_600),
                       price_drop_pct=price_drop_pct, profile_key=profile_key,
                       teto_eur=teto, margem_pct=margem_pct,
                       variantes_permitidas=variantes_permitidas.strip(),
                       exige_envio=exige_envio,
                       bloquear_vendedor_suspeito=bloquear_vendedor_suspeito,
                       notify_enabled=not sensor, notify_backlog=notify_backlog)
        s.add(busca)
        s.commit()
        search_id = busca.id
    # Fora da sessao: rede nunca dentro de transacao aberta.
    _abrir_topico_da_busca(_sf(request), search_id)
    return _redirect("/searches",
                     f"Busca criada, {len(items)} anuncios na primeira pagina. "
                     f"Baseline comeca no proximo ciclo.")


@router.post("/searches/{search_id}/topico")
def criar_topico_da_busca(request: Request, search_id: int):
    sf = _sf(request)
    # Le a busca ANTES de chamar `_abrir_topico_da_busca`, so para poder dar
    # uma mensagem honesta quando ela e sensor: a guarda real (que barra a
    # criacao) fica intacta dentro daquela funcao, essa leitura aqui e so
    # para escolher o texto certo de resposta.
    with sf() as s:
        search = s.get(Search, search_id)
        if search is not None and not search.notify_enabled:
            return _redirect(
                "/searches",
                "Busca sensor nunca notifica, entao nao ganha topico.")
    topico = _abrir_topico_da_busca(sf, search_id)
    if topico:
        return _redirect("/searches", f"Topico {topico} criado no forum.")
    return _redirect("/searches",
                     "Nao deu para criar o topico: confira se o chat e um "
                     "forum, se o token esta salvo e se o bot e administrador "
                     "com o direito de gerenciar topicos.")


@router.post("/searches/{search_id}/toggle")
def toggle_search(request: Request, search_id: int):
    with _sf(request)() as s:
        search = s.get(Search, search_id)
        if search is None:
            return _redirect("/searches", "Busca nao encontrada.")
        search.active = not search.active
        s.commit()
        state = "retomada" if search.active else "pausada"
    return _redirect("/searches", f"Busca {state}.")


@router.post("/searches/{search_id}/rebaseline")
def rebaseline_search(request: Request, search_id: int):
    with _sf(request)() as s:
        search = s.get(Search, search_id)
        if search is None:
            return _redirect("/searches", "Busca nao encontrada.")
        search.baseline_done = False
        s.commit()
    return _redirect("/searches", "Baseline sera refeita no proximo ciclo.")


def _topico_a_fechar(session, search: Search) -> tuple[str, int] | None:
    """O (chat, tópico) que arquivar esta busca pode encerrar — ou None.

    Resolvido ANTES de arquivar, enquanto a busca ainda conta como viva na
    consulta de compartilhamento.

    Quatro guardas, cada uma por um motivo próprio:

    1. sem tópico próprio não há o que fechar;
    2. o tópico GLOBAL é de todo mundo — fechá-lo calaria o painel inteiro;
    3. o mesmo vale para os tópicos de ops (alarmes e rotina);
    4. outra busca VIVA no mesmo tópico é configuração legítima (duas buscas
       de iPhone no tópico "iPhone"), e fechar calaria a outra.

    A comparação é sempre pelo PAR (chat, tópico): o `message_thread_id` é
    sequencial por grupo, então o tópico 12 de um fórum não tem relação nenhuma
    com o tópico 12 de outro.
    """
    # Caminho rapido, e nao a protecao: quem de fato barra o topico ausente e
    # a normalizacao de `resolve_route` + o `not (chat and topico)` abaixo
    # (NULL e 0 chegam aqui os dois como None). Sai cedo para nao pagar a
    # consulta de compartilhamento a toa. Removida, o resultado e o mesmo —
    # e foi assim que a revisao provou que ela nao carrega peso.
    if not search.telegram_topic_id:
        return None
    chat, topico = resolve_route(session, search)
    if not (chat and topico):
        return None
    reservados = [
        (get_setting(session, "telegram_chat_id"),
         _topico_de_setting(session, "telegram_topic_id")),
        (get_setting(session, "error_chat_id"),
         _topico_de_setting(session, "error_topic_id")),
        (get_setting(session, "error_chat_id"),
         _topico_de_setting(session, "rotina_topic_id")),
    ]
    if any(str(chat) == str(c) and topico == t for c, t in reservados if t):
        return None
    outras = session.execute(
        select(Search).where(Search.id != search.id,
                             Search.archived.is_(False),
                             Search.telegram_topic_id == topico)
    ).scalars().all()
    for outra in outras:
        chat_da_outra, _ = resolve_route(session, outra)
        if str(chat_da_outra) == str(chat):
            return None
    return str(chat), int(topico)


BUSCA_ARQUIVADA_ERRO = "busca arquivada"


@router.post("/searches/{search_id}/archive")
def archive_search(request: Request, search_id: int,
                   topico: str = Form("arquivar")):
    """Arquiva a busca e decide o destino do tópico dela.

    `topico`: "manter" | "arquivar" (padrão) | "apagar". A escolha é feita na
    hora do arquivamento porque é ali que se sabe se aquele histórico ainda
    interessa. "apagar" decide COMO encerrar, nunca SE encerrar: ele não fura
    nenhuma guarda de `_topico_a_fechar`.
    """
    with _sf(request)() as s:
        search = s.get(Search, search_id)
        if search is None:
            return _redirect("/searches", "Busca nao encontrada.")
        alvo = _topico_a_fechar(s, search) if topico != "manter" else None
        token = get_setting(s, "telegram_token")
        search.archived = True
        search.active = False
        # A fila pendente desta busca morre com ela. Sem isto, o que já estava
        # enfileirado continuaria saindo depois do arquivamento — e, com o
        # tópico fechado logo abaixo, cada linha viraria uma falha e um alarme.
        canceladas = s.execute(
            update(Notification)
            .where(Notification.search_id == search_id,
                   Notification.status == "pending")
            .values(status="failed", error=BUSCA_ARQUIVADA_ERRO)
        ).rowcount
        s.commit()
    # Depois do commit e fora da sessao: rede nunca dentro de transacao aberta.
    encerrado = False
    if alvo and token:
        try:
            encerrado = fechar_topico(token, alvo[0], alvo[1],
                                      apagar=(topico == "apagar"))
        except Exception:
            log.exception("Falha ao encerrar o topico %s", alvo)
    recado = f"Busca arquivada ({canceladas} alertas pendentes cancelados)."
    if encerrado:
        recado += " Topico " + ("apagado." if topico == "apagar"
                                else "arquivado no forum.")
    elif alvo:
        recado += " O topico nao pode ser encerrado (veja o log)."
    return _redirect("/searches", recado)


def _topico_do_formulario(bruto: str) -> int | None:
    """Traduz o campo Topico do painel para os tres estados da coluna.

    ""     -> None: "nao escolhi". Herda o topico global, e e o UNICO estado
              que autoriza a criacao automatica de topico.
    "0"    -> 0: raiz do grupo, dito de proposito.
    "N"    -> N.
    lixo   -> None, a mesma leitura do vazio (campo digitado a mao no painel;
              derrubar o formulario inteiro por um dedo errado seria pior).

    NAO escrever `int(bruto) or None` aqui, nem `bruto or None` em quem chama:
    e esse `or` que transforma o 0 escolhido pelo dono em NULL antes de
    qualquer roteamento ver, e foi assim que o defeito nasceu no projeto
    irmao. O zero tem de ATRAVESSAR ate a borda do payload, onde "raiz" se
    escreve OMITINDO a chave `message_thread_id`.
    """
    bruto = (bruto or "").strip()
    if not bruto:
        return None
    try:
        valor = int(bruto)
    except ValueError:
        return None
    # Negativo nao e topico: um `message_thread_id` e o id da mensagem que
    # abriu o topico, sempre positivo. Vira "nao escolhi".
    return valor if valor >= 0 else None


@router.post("/searches/{search_id}/update")
def update_search(request: Request, search_id: int, name: str = Form(...),
                  chat_id: str = Form(...), min_score: int = Form(...),
                  interval_minutes: int = Form(...),
                  price_drop_pct: int = Form(...),
                  profile_key: str = Form("generico"),
                  teto_eur: str | None = Form(None),
                  margem_pct: int | None = Form(None),
                  variantes_permitidas: str | None = Form(None),
                  exige_envio: bool | None = Form(None),
                  bloquear_vendedor_suspeito: bool = Form(False),
                  sensor: bool = Form(False), notify_backlog: bool = Form(False),
                  telegram_topic_id: str = Form("")):
    if not _profile_key_valida(profile_key):
        return _redirect("/searches", f"Tipo de produto desconhecido: {profile_key}")
    if margem_pct is not None and not 0 <= margem_pct <= 100:
        return _redirect("/searches",
                         f"Margem invalida: {margem_pct} (use 0 a 100)")
    try:
        teto = _teto_do_form(teto_eur) if teto_eur is not None else None
    except ValueError:
        return _redirect("/searches", f"Teto invalido: {teto_eur}")
    with _sf(request)() as s:
        search = s.get(Search, search_id)
        if search is None:
            return _redirect("/searches", "Busca nao encontrada.")
        era_sensor = not search.notify_enabled
        # O chat ANTIGO, lido antes de qualquer sobrescrita: e ele que decide
        # se o topico digitado ainda vale (ver o `trocou_de_chat` abaixo).
        chat_antigo = search.chat_id or ""
        search.name = name.strip()
        search.chat_id = chat_id.strip()
        trocou_de_chat = search.chat_id != chat_antigo
        search.min_score = min(max(min_score, 0), 100)
        search.interval_minutes = min(max(interval_minutes, 1), 525_600)
        search.price_drop_pct = price_drop_pct
        # Campo AUSENTE do POST significa "nao mexi nisto", e nao "apague".
        # Campo presente e VAZIO continua significando "sem teto" — e assim que
        # o dono limpa o teto pelo formulario, que sempre manda os tres.
        if teto_eur is not None:
            search.teto_eur = teto
        if margem_pct is not None:
            search.margem_pct = margem_pct
        if variantes_permitidas is not None:
            search.variantes_permitidas = variantes_permitidas.strip()
        # Ausente do POST e "nao mexi nisto": um formulario parcial nao pode
        # ligar a trava do envio numa busca de carro por omissao.
        if exige_envio is not None:
            search.exige_envio = exige_envio
        # Caixa comum (`Form(False)`), e nao tri-estado como `exige_envio`: o
        # formulario da busca sempre manda o estado inteiro desta caixa, entao
        # ausente E "desmarcada". O tri-estado do vizinho existe porque o
        # `exige_envio` nao tem caixa no painel e e ligado por script.
        search.bloquear_vendedor_suspeito = bloquear_vendedor_suspeito
        # So vale para o que a busca coletar DAQUI PRA FRENTE: o anuncio ja
        # coletado guarda o perfil da PRIMEIRA busca que o viu
        # (app.sweeps.profile_key_do_anuncio) e nunca e reclassificado.
        search.profile_key = profile_key
        search.notify_enabled = not sensor
        virou_alerta = era_sensor and search.notify_enabled
        search.notify_backlog = notify_backlog
        # Chat novo, topico velho nao vale: um `message_thread_id` so existe
        # dentro do grupo em que nasceu, e o formulario PRE-PREENCHE o campo
        # com o topico do chat antigo. O caminho e curto e realista: busca no
        # forum global com topico 12 auto-criado; o dono da a ela um grupo
        # proprio digitando `-100888` em chat_id; o campo topico ja vem com
        # 12; salva. O destino viraria ("-100888", 12) — o id de um topico de
        # um grupo mandado para dentro de outro, exatamente a falha
        # PERMANENTE que `resolve_route` se recusa a produzir por heranca.
        #
        # Zerar para None (e nao recusar a edicao inteira) e o util: a busca
        # volta a "nao escolhi", herda o topico global do chat novo quando ha
        # um, e continua elegivel para ganhar topico automatico.
        if trocou_de_chat:
            search.telegram_topic_id = None
        else:
            search.telegram_topic_id = _topico_do_formulario(telegram_topic_id)
        s.commit()
    # Sensor nao ganha topico ao nascer. Se ele passa a alertar, abre o topico
    # agora, fora da transacao, pelo mesmo caminho seguro do cadastro normal.
    if virou_alerta:
        _abrir_topico_da_busca(_sf(request), search_id)
    recado = "Busca atualizada."
    if trocou_de_chat:
        recado += (" Chat trocado: o topico anterior nao vale no chat novo "
                   "e foi limpo.")
    return _redirect("/searches", recado)


def price_svg(points: list[tuple[datetime, float]],
              width: int = 600, height: int = 120) -> str:
    if len(points) < 2:
        return ""
    prices = [price for _dt, price in points]
    low, high = min(prices), max(prices)
    span = (high - low) or 1.0
    step = width / (len(points) - 1)
    coords = []
    for index, (_dt, price) in enumerate(points):
        x = index * step
        y = height - 10 - (price - low) / span * (height - 20)
        coords.append(f"{x:.0f},{y:.0f}")
    return (f'<svg class="chart" viewBox="0 0 {width} {height}" '
            f'width="100%" height="{height}">'
            f'<polyline points="{" ".join(coords)}"/></svg>')


@router.get("/listings")
def listings_page(request: Request, msg: str = "", search_id: int = 0,
                  status: str = "", min_score: int = 0, q: str = ""):
    with _sf(request)() as s:
        searches = s.execute(select(Search).where(Search.archived.is_(False))
                             .order_by(Search.created_at)).scalars().all()
        latest = (select(Analysis.listing_id,
                         func.max(Analysis.id).label("aid"))
                  .where(Analysis.status == "done")
                  .group_by(Analysis.listing_id).subquery())
        query = (select(Listing, Analysis)
                 .outerjoin(latest, latest.c.listing_id == Listing.id)
                 .outerjoin(Analysis, Analysis.id == latest.c.aid))
        if search_id:
            # O filtro passa pela associacao: o anuncio pode estar em varias
            # buscas, e o in_ evita duplicar a linha na listagem.
            query = query.where(Listing.id.in_(
                select(ListingSearch.listing_id)
                .where(ListingSearch.search_id == search_id)))
        if status:
            query = query.where(Listing.status == status)
        if q:
            query = query.where(Listing.title.ilike(f"%{q}%"))
        if min_score:
            query = query.where(Analysis.score >= min_score)
        rows = s.execute(query.order_by(Listing.first_seen_at.desc())
                         .limit(200)).all()
        dropped = set(s.execute(
            select(PricePoint.listing_id).group_by(PricePoint.listing_id)
            .having(func.count() > 1)).scalars())
    return templates.TemplateResponse(
        request=request, name="listings.html",
        context={"msg": msg, "rows": rows, "searches": searches,
                 "dropped": dropped, "search_id": search_id,
                 "status": status, "min_score": min_score, "q": q})


@router.get("/listings/review")
def listing_review_page(request: Request, msg: str = ""):
    """Mostra filas simples para revisar as analises mais recentes."""
    with _sf(request)() as s:
        latest = (select(Analysis.listing_id,
                         func.max(Analysis.id).label("aid"))
                  .where(Analysis.status == "done")
                  .group_by(Analysis.listing_id).subquery())
        # Analysis nao guarda search_id. Assim como o PROD-003, usamos a
        # primeira associacao como a busca de origem historica do anuncio.
        first_search_id = (
            select(ListingSearch.search_id)
            .where(ListingSearch.listing_id == Listing.id)
            .order_by(ListingSearch.first_seen_at, ListingSearch.search_id)
            .limit(1)
            .correlate(Listing)
            .scalar_subquery()
        )
        base_query = (
            select(Listing, Analysis, Search)
            .join(latest, latest.c.listing_id == Listing.id)
            .join(Analysis, Analysis.id == latest.c.aid)
            .join(Search, Search.id == first_search_id)
        )
        order = (Listing.first_seen_at.desc(), Listing.id)
        unevaluated = s.execute(
            base_query.where(
                Analysis.is_product.is_(True),
                Analysis.human_verdict.is_(None),
            ).order_by(*order).limit(200)
        ).all()
        candidatos = s.execute(
            base_query.where(Analysis.is_product.is_(True))
            .order_by(*order).limit(REVISAO_LOTE)
        ).all()
        below_cutoff = [linha for linha in candidatos
                        if not no_alvo(linha[2], linha[0], linha[1])
                        ][:REVISAO_TETO]
    return templates.TemplateResponse(
        request=request,
        name="listing_review.html",
        context={
            "msg": msg,
            "unevaluated": unevaluated,
            "below_cutoff": below_cutoff,
        },
    )


@router.get("/listings/{listing_id}")
def listing_page(request: Request, listing_id: str, msg: str = ""):
    with _sf(request)() as s:
        listing = s.get(Listing, listing_id)
        if listing is None:
            return _redirect("/listings", "Anuncio nao encontrado.")
        analyses = s.execute(
            select(Analysis).where(Analysis.listing_id == listing_id)
            .order_by(Analysis.created_at.desc())).scalars().all()
        points = s.execute(
            select(PricePoint).where(PricePoint.listing_id == listing_id)
            .order_by(PricePoint.observed_at, PricePoint.id)).scalars().all()
        searches = s.execute(
            select(Search)
            .join(ListingSearch, ListingSearch.search_id == Search.id)
            .where(ListingSearch.listing_id == listing_id)
            .order_by(Search.created_at, Search.id)).scalars().all()
    evaluation = next((a for a in analyses if a.status == "done"), None)
    chart = price_svg([(p.observed_at, p.price) for p in points])
    attrs = json.loads(listing.attrs or "{}")
    analyses_view = [{"a": a,
                      "defects": defeitos_extraidos(a),
                      "red_flags": json.loads(a.risk_flags or "[]")}
                     for a in analyses]
    return templates.TemplateResponse(
        request=request, name="listing.html",
        context={"msg": msg, "l": listing, "attrs": attrs, "searches": searches,
                 "analyses": analyses_view, "evaluation": evaluation,
                 "chart": chart})


@router.post("/listings/{listing_id}/discard")
def discard_listing(request: Request, listing_id: str):
    with _sf(request)() as s:
        listing = s.get(Listing, listing_id)
        if listing is None:
            return _redirect("/listings", "Anuncio nao encontrado.")
        listing.discarded = True
        s.execute(delete(Notification).where(
            Notification.listing_id == listing_id,
            Notification.status == "pending"))
        s.commit()
    return _redirect(f"/listings/{listing_id}",
                     "Anuncio descartado, nao sera mais notificado.")


@router.post("/listings/{listing_id}/evaluate")
def evaluate_listing(request: Request, listing_id: str,
                     veredito: str = Form(...),
                     observacao: str = Form("")):
    """Registra feedback diagnostico sobre a analise concluida mais recente."""
    if veredito not in {"boa", "ruim"}:
        return _redirect(f"/listings/{listing_id}", "Avaliacao invalida.")
    with _sf(request)() as s:
        listing = s.get(Listing, listing_id)
        if listing is None:
            return _redirect("/listings", "Anuncio nao encontrado.")
        analysis = s.execute(
            select(Analysis).where(
                Analysis.listing_id == listing_id,
                Analysis.status == "done",
            ).order_by(Analysis.created_at.desc(), Analysis.id.desc())
        ).scalars().first()
        if analysis is None:
            return _redirect(f"/listings/{listing_id}",
                             "Anuncio ainda nao tem analise concluida.")
        # A primeira associacao e a origem historica do anuncio. Consultamos o
        # limiar apenas aqui e copiamos o numero; mudancas futuras na busca nao
        # alteram a avaliacao ja registrada.
        search = s.execute(
            select(Search)
            .join(ListingSearch, ListingSearch.search_id == Search.id)
            .where(ListingSearch.listing_id == listing_id)
            .order_by(ListingSearch.first_seen_at, Search.id)
        ).scalars().first()
        if search is None:
            return _redirect(f"/listings/{listing_id}",
                             "Anuncio sem busca vinculada.")
        analysis.human_verdict = veredito
        analysis.human_note = observacao.strip() or None
        analysis.evaluated_at = utcnow()
        analysis.evaluation_score = analysis.score
        analysis.evaluation_min_score = search.min_score
        s.commit()
    return _redirect(f"/listings/{listing_id}", "Avaliacao registrada.")


@router.get("/system")
def system_page(request: Request, msg: str = ""):
    with _sf(request)() as s:
        cfg = config_efetiva(s, request.app.state.cfg)
        origem_ia = {campo: ROTULOS_ORIGEM[valor]
                    for campo, valor in origens(s, request.app.state.cfg).items()}
        backlog = s.execute(select(func.count()).select_from(Analysis)
                            .where(Analysis.status == "pending")).scalar()
        failed = s.execute(select(func.count()).select_from(Analysis)
                           .where(Analysis.status == "failed")).scalar()
        ops = s.execute(select(Notification)
                        .where(Notification.reason == "ops")
                        .order_by(Notification.created_at.desc())
                        .limit(20)).scalars().all()
        uncertain_notifications = s.execute(
            select(Notification)
            .where(Notification.status == "delivery_unknown")
            .order_by(Notification.created_at)
        ).scalars().all()
        waiting_seller_count = s.execute(
            select(func.count()).select_from(Notification)
            .where(Notification.status == "waiting_seller")
        ).scalar()
        pending_oldest = s.execute(
            select(func.min(Notification.created_at))
            .where(Notification.status == "pending")
        ).scalar()
        pending_oldest_seconds = (
            max(0, int((utcnow() - pending_oldest).total_seconds()))
            if pending_oldest is not None else None)
        seller_limit = limites.teto_configurado(
            s, limites.CHAVE_VENDEDORES_DIA)
        seller_usage = 0
        if seller_limit > 0:
            seller_limit = limites.teto(s, limites.CHAVE_VENDEDORES_DIA)
            seller_usage = max(0, seller_limit - limites.resta_vendedores(s))
        token_set = bool(get_setting(s, "telegram_token"))
        error_chat = get_setting(s, "error_chat_id")
        telegram_chat_id = get_setting(s, "telegram_chat_id")
        telegram_topic_id = get_setting(s, "telegram_topic_id")
        error_topic_id = get_setting(s, "error_topic_id")
        rotina_topic_id = get_setting(s, "rotina_topic_id")
        gemini_key_set = bool(get_setting(s, "gemini_api_key"))
        groq_key_set = bool(get_setting(s, "groq_api_key"))
    quotas = _pool_atual(request, cfg).quotas_today()
    backups = sorted(Path(cfg.backup_dir).glob("wallapop-*.db"), reverse=True)
    return templates.TemplateResponse(
        request=request, name="system.html",
        context={"msg": msg, "backlog": backlog, "failed": failed, "ops": ops,
                 "uncertain_notifications": uncertain_notifications,
                 "unknown_count": len(uncertain_notifications),
                 "waiting_seller_count": waiting_seller_count,
                 "pending_oldest_seconds": pending_oldest_seconds,
                 "seller_usage": seller_usage, "seller_limit": seller_limit,
                 "seller_reserved": limites.VENDEDORES_RESERVA_ALERTAS,
                 "quotas": quotas, "token_set": token_set,
                 "error_chat": error_chat, "telegram_chat_id": telegram_chat_id,
                 "telegram_topic_id": telegram_topic_id,
                 "error_topic_id": error_topic_id,
                 "rotina_topic_id": rotina_topic_id, "backups": backups,
                 "cfg": cfg, "origem_ia": origem_ia,
                 "gemini_key_set": gemini_key_set, "groq_key_set": groq_key_set})


@router.post("/system/notifications/{notification_id}/resolve")
def resolve_uncertain_notification(request: Request, notification_id: int,
                                   action: str = Form(...)):
    if action not in {"mark_sent", "retry"}:
        raise HTTPException(status_code=400, detail="acao invalida")
    with _sf(request)() as s:
        row = s.get(Notification, notification_id)
        if row is None or row.status != "delivery_unknown":
            raise HTTPException(status_code=409, detail="envio nao esta incerto")
        row.status = "sent" if action == "mark_sent" else "pending"
        row.error = f"resolvido manualmente: {action}"
        if action == "mark_sent":
            row.sent_at = row.sent_at or utcnow()
        transition = (row.id, row.status, row.seller_error_kind,
                      row.telegram_message_id)
        s.commit()
    log.info("notification transition notification_id=%s status=%s "
             "seller_result=%s telegram_message_id=%s", *transition)
    return _redirect("/system", "Envio incerto atualizado.")


# ------------------------------------------------------------------- /status
#
# Agrega o que ja existe (T1.19): nenhuma fonte nova, so leitura e exibicao do
# que as tarefas anteriores ja produzem. Ver notas da tarefa 1.19.


def _extraido(bruto: str | None) -> dict:
    """O `extracted` de uma Analysis como dict. Coluna torta ou vazia vira {}."""
    try:
        dados = json.loads(bruto or "{}")
    except (TypeError, ValueError):
        return {}
    return dados if isinstance(dados, dict) else {}


def _quotas_com_dia(pool) -> list[dict]:
    """`quotas_today()` (T1.3) com o dia vigente no fuso de cada provedor, para
    a barra do dia saber quando ela vira sem o painel repetir o fuso."""
    from app.ai.providers import dia_da_cota

    especificacoes = {}
    for spec in list(getattr(pool, "chain_analyze", None) or []) + \
                list(getattr(pool, "chain_confirm", None) or []):
        nome = getattr(spec, "name", None)
        if nome and nome not in especificacoes:
            especificacoes[nome] = spec
    saida = []
    for quota in pool.quotas_today():
        provider = getattr(especificacoes.get(quota["model"]), "provider", "gemini")
        saida.append({**quota, "dia": dia_da_cota(provider)})
    return saida


def _incrementais_vazias(request: Request) -> dict[int, int]:
    """O contador de morte silenciosa (varreduras incrementais seguidas sem
    nenhum item, por busca). Vive SO em memoria no worker, de proposito (ver
    app/worker.py): sem worker rodando (testes, processo recem-subido) o
    painel mostra zero, nunca erro.
    """
    worker = request.app.state.worker
    return dict(getattr(worker, "_incrementais_vazias", {}) or {})


def _por_busca(session, agora: datetime, vazias: dict[int, int]) -> list[dict]:
    """Uma linha por busca viva: agenda, bloqueio (T1.17) e o total remoto
    (`Search.total_remoto`, o oraculo de `cursor.remaining_documents`)."""
    searches = session.execute(
        select(Search).where(Search.archived.is_(False))
        .order_by(Search.created_at)).scalars().all()
    return [{
        "id": search.id,
        "nome": search.name,
        "ativa": search.active,
        "ultima_incremental": search.last_incremental_at,
        "ultima_completa": search.full_sweep_done_at,
        "bloqueada": limites.busca_bloqueada(search, agora),
        "blocked_until": search.blocked_until,
        "block_level": search.block_level,
        "total_remoto": search.total_remoto,
        "retomada_parcial": search.full_sweep_cursor is not None,
        "vazias_seguidas": vazias.get(search.id, 0),
    } for search in searches]


def _fila_status(session) -> dict:
    """Backlog das duas filas persistidas, com a idade do item mais velho."""
    ia_pendentes = session.execute(
        select(func.count()).select_from(Analysis)
        .where(Analysis.status == "pending")).scalar()
    ia_mais_velha = session.execute(
        select(func.min(Analysis.created_at))
        .where(Analysis.status == "pending")).scalar()
    tg_pendentes = session.execute(
        select(func.count()).select_from(Notification)
        .where(Notification.status == "pending")).scalar()
    tg_mais_velha = session.execute(
        select(func.min(Notification.created_at))
        .where(Notification.status == "pending")).scalar()
    return {"ia_pendentes": ia_pendentes, "ia_mais_velha": ia_mais_velha,
            "tg_pendentes": tg_pendentes, "tg_mais_velha": tg_mais_velha}


def _recusas(session, limite: int = 10) -> dict:
    """Recusas da IA por motivo (T1.12): `refused_reason` mora no payload
    guardado (`Analysis.extracted`), nunca numa coluna propria."""
    brutos = session.execute(
        select(Analysis.extracted).where(Analysis.is_product.is_(False))
    ).scalars().all()
    contagem = Counter(
        _extraido(bruto).get("refused_reason") or SEM_MOTIVO_DECLARADO
        for bruto in brutos)
    return {"top": contagem.most_common(limite), "total": sum(contagem.values())}


def _fora_do_catalogo_e_sem_chave(session, limite: int = 10) -> tuple[dict, list[dict]]:
    """Duas leituras da MESMA populacao (T1.11): anuncios reconhecidos como
    produto mas sem chave nenhuma (`variant_key` e `fallback_key` nulos), onde
    `unknown_spec` mora. "geracao nao declarada" do Ray-Ban aparece aqui.
    """
    linhas = session.execute(
        select(Analysis.profile_key, Analysis.extracted)
        .where(Analysis.is_product.is_(True),
              Analysis.variant_key.is_(None),
              Analysis.fallback_key.is_(None))
    ).all()
    contagem_unknown: Counter = Counter()
    contagem_perfil: Counter = Counter()
    for profile_key, bruto in linhas:
        contagem_perfil[profile_key or "generico"] += 1
        unknown = _extraido(bruto).get("unknown")
        if unknown:
            contagem_unknown[str(unknown)] += 1
    fora_catalogo = {"top": contagem_unknown.most_common(limite),
                     "total": sum(contagem_unknown.values())}
    sem_chave = [{"perfil": perfil, "quantos": quantos}
                for perfil, quantos in contagem_perfil.most_common()]
    return fora_catalogo, sem_chave


def _vetos_premium(session, limite: int = 10) -> dict:
    """Vetos do juiz premium por motivo (T1.14: `deal_confirmed=False`)."""
    linhas = session.execute(
        select(Analysis.confirm_reason, func.count())
        .where(Analysis.deal_confirmed.is_(False))
        .group_by(Analysis.confirm_reason)
    ).all()
    contagem: Counter = Counter()
    for motivo, quantos in linhas:
        contagem[motivo or SEM_MOTIVO_DECLARADO] += quantos
    return {"top": contagem.most_common(limite), "total": sum(contagem.values())}


def _alertas_por_juiz(session) -> dict:
    """Alertas ENVIADOS, com/sem a confirmacao premium (ADR 0024/0029, T1.14):
    fonte unica `Notification.juiz_no_envio`, o mesmo carimbo que o aviso
    `AVISO_SEM_JUIZ` na mensagem."""
    linhas = session.execute(
        select(Notification.juiz_no_envio, func.count())
        .where(Notification.status == "sent")
        .group_by(Notification.juiz_no_envio)
    ).all()
    saida = {"premium": 0, "sem_juiz": 0, "nao_registrado": 0}
    for valor, quantos in linhas:
        chave = valor if valor in ("premium", "sem_juiz") else "nao_registrado"
        saida[chave] += quantos
    return saida


@router.get("/status")
def status_page(request: Request, msg: str = ""):
    agora = utcnow()
    with _sf(request)() as s:
        cfg = config_efetiva(s, request.app.state.cfg)
        buscas = _por_busca(s, agora, _incrementais_vazias(request))
        fila = _fila_status(s)
        freio = limites.estado_freio(s)
        banco = espaco.retrato(s, cfg)
        recusas = _recusas(s)
        fora_catalogo, sem_chave = _fora_do_catalogo_e_sem_chave(s)
        vetos = _vetos_premium(s)
        juiz = _alertas_por_juiz(s)
    quotas = _quotas_com_dia(_pool_atual(request, cfg))
    worker = request.app.state.worker
    heartbeat_idade_s = None
    if worker is not None and worker.last_loop_at is not None:
        heartbeat_idade_s = int((agora - worker.last_loop_at).total_seconds())
    return templates.TemplateResponse(
        request=request, name="status.html",
        context={"msg": msg, "buscas": buscas, "fila": fila, "freio": freio,
                 "banco": banco, "recusas": recusas,
                 "fora_catalogo": fora_catalogo, "sem_chave": sem_chave,
                 "vetos": vetos, "juiz": juiz, "quotas": quotas,
                 "heartbeat_idade_s": heartbeat_idade_s,
                 "worker_vivo": bool(worker is not None and worker.is_alive())})


@router.post("/system/telegram")
def save_telegram(request: Request, telegram_token: str = Form(""),
                  error_chat_id: str = Form(""),
                  telegram_chat_id: str = Form(""),
                  telegram_topic_id: str = Form(""),
                  error_topic_id: str = Form(""),
                  rotina_topic_id: str = Form("")):
    with _sf(request)() as s:
        if telegram_token.strip():
            set_setting(s, "telegram_token", telegram_token.strip())
        for chave, valor in (("error_chat_id", error_chat_id),
                             ("telegram_chat_id", telegram_chat_id),
                             ("telegram_topic_id", telegram_topic_id),
                             ("error_topic_id", error_topic_id),
                             ("rotina_topic_id", rotina_topic_id)):
            set_setting(s, chave, valor.strip())
        s.commit()
    return _redirect("/system", "Configuracao do Telegram salva.")


@router.post("/system/telegram/topico")
def criar_topico_de_ops(request: Request, qual: str = Form(...)):
    """Cria o tópico de alarmes ou o de rotina no chat de ops.

    `qual`: "error_topic_id" | "rotina_topic_id".
    """
    nomes = {"error_topic_id": "Alarmes", "rotina_topic_id": "Rotina"}
    if qual not in nomes:
        return _redirect("/system", "Topico desconhecido.")
    with _sf(request)() as s:
        token = get_setting(s, "telegram_token")
        chat = get_setting(s, "error_chat_id")
    if not (token and chat):
        return _redirect("/system", "Configure token e chat de ops antes.")
    try:
        if not chat_e_forum(token, chat):
            return _redirect("/system", "O chat de ops nao esta em modo forum.")
        topico = criar_topico(token, chat, nomes[qual])
    except Exception:
        log.exception("Falha ao criar o topico de ops %s", qual)
        topico = None
    if not topico:
        return _redirect("/system", "Nao deu para criar o topico (veja o log).")
    with _sf(request)() as s:
        set_setting(s, qual, str(topico))
        s.commit()
    return _redirect("/system", f"Topico '{nomes[qual]}' criado ({topico}).")


@router.post("/system/telegram/test")
def test_telegram(request: Request, chat_id: str = Form("")):
    with _sf(request)() as s:
        token = get_setting(s, "telegram_token")
        target = chat_id.strip() or get_setting(s, "error_chat_id")
    if not token or not target:
        return _redirect("/system", "Configure token e chat antes de testar.")
    send_fn = request.app.state.send_test_fn or send_test
    ok, detail = send_fn(token, target)
    prefix = "Teste OK" if ok else "Teste falhou"
    return _redirect("/system", f"{prefix}: {detail}")


def _numero(bruto: str, conversor, rotulo: str,
            minimo: float | None = None, maximo: float | None = None) -> None:
    """Confere que o texto vira numero (e cabe na faixa), ou levanta ValueError.

    Sem isto, "abc" ia parar no banco: `config_efetiva` descartava com um
    warning que ninguem le, e a etiqueta do painel dizia "salvo aqui" sobre um
    valor que nao valia nada. No caso do centro era pior, porque latitude e
    texto: "abc" atravessava tudo e congelava nos `api_params` da busca.
    """
    try:
        valor = conversor(bruto)
    except (TypeError, ValueError):
        raise ValueError(f"{rotulo} precisa ser um numero ('{bruto}' nao e)")
    fora = ((minimo is not None and valor < minimo)
            or (maximo is not None and valor > maximo))
    if fora:
        raise ValueError(f"{rotulo} precisa estar entre {minimo} e {maximo}")


@router.post("/system/ia")
def save_ia(request: Request, gemini_api_key: str | None = Form(None),
            limpar_gemini_api_key: bool = Form(False),
            gemini_analyze_models: str | None = Form(None),
            gemini_confirm_models: str | None = Form(None),
            groq_api_key: str | None = Form(None),
            limpar_groq_api_key: bool = Form(False),
            groq_model: str | None = Form(None),
            groq_daily_budget: str | None = Form(None),
            groq_min_interval: str | None = Form(None),
            center_lat: str | None = Form(None),
            center_lon: str | None = Form(None)):
    from app.ai.providers import parse_chain
    from app.config_dinamica import valores_no_banco

    enviados = {
        "gemini_analyze_models": gemini_analyze_models,
        "gemini_confirm_models": gemini_confirm_models,
        "groq_model": groq_model,
        "groq_daily_budget": groq_daily_budget,
        "groq_min_interval": groq_min_interval,
        "center_lat": center_lat,
        "center_lon": center_lon,
    }
    # campo ausente no POST e "sem mudanca", nunca "apague": um formulario
    # parcial nao pode zerar o que o dono salvou noutra tela
    enviados = {campo: bruto.strip() for campo, bruto in enviados.items()
                if bruto is not None}
    try:
        for campo in ("gemini_analyze_models", "gemini_confirm_models"):
            if enviados.get(campo):
                parse_chain(enviados[campo])
        if enviados.get("groq_daily_budget"):
            _numero(enviados["groq_daily_budget"], int, "o orcamento diario do Groq",
                    minimo=1)
        if enviados.get("groq_min_interval"):
            _numero(enviados["groq_min_interval"], float,
                    "o intervalo minimo do Groq", minimo=0)
        if enviados.get("center_lat"):
            _numero(enviados["center_lat"], float, "a latitude do centro",
                    minimo=-90, maximo=90)
        if enviados.get("center_lon"):
            _numero(enviados["center_lon"], float, "a longitude do centro",
                    minimo=-180, maximo=180)
    except ValueError as exc:
        return _redirect("/system", f"Erro: {exc}")
    # segredo em branco nunca sobrescreve o que ja esta salvo (mesmo padrao do
    # token do Telegram); so o checkbox dedicado apaga de proposito
    if limpar_gemini_api_key:
        enviados["gemini_api_key"] = ""
    elif (gemini_api_key or "").strip():
        enviados["gemini_api_key"] = gemini_api_key.strip()
    if limpar_groq_api_key:
        enviados["groq_api_key"] = ""
    elif (groq_api_key or "").strip():
        enviados["groq_api_key"] = groq_api_key.strip()
    with _sf(request)() as s:
        efetiva = config_efetiva(s, request.app.state.cfg)
        guardados = valores_no_banco(s)
        valores = {}
        for campo, bruto in enviados.items():
            # gravar o valor que ja vale promoveria o campo a "salvo aqui" sem
            # ninguem ter mudado nada, e a etiqueta de procedencia passaria a
            # mentir sobre o formulario inteiro
            if bruto == str(getattr(efetiva, campo, "") or ""):
                continue
            if not bruto and campo not in guardados:
                continue  # nada salvo aqui: nao ha o que apagar
            valores[campo] = bruto
        if not valores:
            return _redirect("/system", "Nada mudou na configuracao de IA.")
        set_settings(s, valores)
    return _redirect("/system", "Configuracao de IA salva.")


@router.post("/system/ia/test")
def test_ia(request: Request):
    """Faz uma chamada real de IA com as chaves vigentes e diz quem atendeu.

    Espelha o teste do Telegram pelo mesmo motivo: colar uma chave invalida e
    o erro mais provavel desta tela, e sem prova imediata ele so apareceria
    horas depois como silencio (nenhum anuncio analisado).
    """
    from app.ai.providers import AllProvidersExhausted, MalformedResponse, pool_efetivo

    # Um clique gasta uma requisicao de CADA modelo da cadeia (o pool conta
    # antes de chamar e segue adiante quando o provedor recusa), e cada POST
    # monta um pool novo, sem o recuo em memoria que segura a mao. Sem esta
    # trava, vinte cliques com a chave errada zeravam a cota do dia.
    agora = time.monotonic()
    ultimo = getattr(request.app.state, "ia_test_last", 0.0) or 0.0
    if agora - ultimo < IA_TEST_COOLDOWN_S:
        faltam = int(IA_TEST_COOLDOWN_S - (agora - ultimo)) + 1
        return _redirect("/system", f"Espere {faltam}s para testar de novo "
                                    f"(cada teste gasta cota dos modelos).")
    pool_fn = request.app.state.ia_pool_fn or (
        lambda: pool_efetivo(_sf(request), request.app.state.cfg))
    pool = pool_fn()
    # cadeia de analise, nao a de confirmacao: os modelos dela tem 500 chamadas
    # por dia contra 20, entao o teste sai da parte barata do orcamento
    chain = pool.chain_analyze
    if not chain:
        return _redirect(
            "/system", "Configure a chave do Gemini ou a do Groq antes de testar.")
    request.app.state.ia_test_last = agora
    try:
        _dados, modelo = pool.complete_json(
            chain,
            "Responda apenas com um objeto JSON, nada mais.",
            'Responda com o JSON exato: {"ok": true}')
    except AllProvidersExhausted as exc:
        falhas = exc.falhas_de_provedor
        if falhas:
            # chave invalida cai aqui: o 401 rotaciona a cadeia igual a um 5xx
            # e chegava como "acabou a cota", que manda o dono esperar amanha
            # por um problema que ele resolve agora
            detalhe = ", ".join(f"{modelo} ({motivo})"
                                for modelo, motivo in falhas.items())
            return _redirect("/system", f"Teste falhou: o provedor recusou a "
                                        f"chamada, confira a chave. {detalhe}")
        return _redirect(
            "/system",
            "Teste falhou: a cota de hoje acabou em todos os provedores configurados.")
    except MalformedResponse as exc:
        return _redirect("/system", f"Teste falhou: resposta invalida de {exc.model}.")
    return _redirect("/system", f"Teste OK: {modelo} respondeu.")


@router.post("/system/backup")
def manual_backup(request: Request):
    cfg = request.app.state.cfg
    dest = run_backup(cfg.db_path, cfg.backup_dir, cfg.backup_keep)
    return _redirect("/system", f"Backup criado: {dest.name}")


# ---------------------------------------------- geracao assistida de perfil
#
# T1.20: dois caminhos para o MESMO rascunho de formulario (`_normalizar_sugestao`).
# Ver notas da tarefa 1.20 e app/products/declarativo.py.
#
# Caminho 1 (`POST /profiles/sugestao`): o bot pede ao proprio pool de IA.
# Caminho 2 (`POST /profiles/sugestao/colar`): o dono pede o texto pronto
# (`GET /profiles/sugestao/pedido`), cola em outra IA pela web (Gemini, etc.) e
# traz a resposta de volta, para o dia em que a cota do bot tiver acabado. Sem
# LLM nenhum aqui, entao sem cota e sem cooldown.
#
# Regra longa nao custa cota (a cota do bot e por REQUISICAO por dia, e as
# regras vao uma vez por lote de 15-20 anuncios). Custa ATENCAO: quem atende o
# volume e um modelo pequeno, e afogar a regra que separa um modelo do outro em
# quatrocentas linhas degrada a extracao de tudo.
MAX_PROMPT_RULES = 6000

# Cooldown POR PROCESSO (`request.app.state.sugestao_last`, inicializado em
# app/api/main.py): este bot nao tem sessao de usuario, entao um escalar basta
# (ao contrario do dict por usuario da OLX). Mora no estado do app, e nao numa
# variavel de modulo, para cada teste (`web`, que sobe um app novo) comecar
# zerado, sem um teste vazar cooldown para o proximo.
SUGESTAO_COOLDOWN_SECONDS = 20.0

SUGESTAO_SCHEMA = {
    "type": "object",
    "properties": {
        "display_name": {"type": "string"},
        "display_name_plural": {"type": "string"},
        "noun": {"type": "string"},
        "prompt_rules": {"type": "string"},
        "ruido": {"type": "array", "items": {"type": "string"}},
        "acompanha": {"type": "array", "items": {"type": "string"}},
        "sinonimos": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {"de": {"type": "string"}, "para": {"type": "string"}},
                "required": ["de", "para"],
            },
        },
    },
    "required": ["display_name", "prompt_rules"],
}


class SugestaoIn(BaseModel):
    produto: str


class ColarIn(BaseModel):
    texto: str


class PerfilNovoIn(BaseModel):
    """Um perfil criado pelo painel. Tudo dado, nada executavel."""

    key: str
    display_name: str
    display_name_plural: str | None = None
    noun: str | None = None
    prompt_rules: str | None = None
    sinonimos: dict[str, str] | None = None
    ruido: list[str] | None = None
    acompanha: list[str] | None = None
    ref_price_floor_eur: int | None = None
    example_url: str | None = None


# Uma resposta de perfil nao passa de alguns milhares de caracteres. O teto
# esta aqui para o caso de colar a pagina inteira por engano, e nao como
# validacao de conteudo.
MAX_TEXTO_COLADO = 40_000


def _normalizar_sugestao(saida: dict) -> dict:
    """Resposta de IA -> os campos do formulario de perfil novo.

    UMA funcao, dois consumidores: a sugestao pedida ao pool e a resposta
    colada de outra IA tem que chegar ao formulario do mesmo jeito. Duas
    versoes divergiriam, e o dia em que a colada produzisse um formato
    diferente seria um dia perdido procurando o erro no lugar errado.

    O que sai daqui e RASCUNHO de formulario, nao configuracao gravada: o
    truncamento existe para caber nos limites que `criar_profile` cobra
    depois. A normalizacao do vocabulario e a mesma da porta de escrita
    (`tokens`, `mapa_de_sinonimos`), para o dono ver no formulario exatamente o
    que seria gravado.
    """
    sinonimos = mapa_de_sinonimos({
        str(par.get("de", "")): str(par.get("para", ""))
        for par in (saida.get("sinonimos") or [])
        if isinstance(par, dict) and par.get("de") and par.get("para")
    })
    return {
        "display_name": str(saida.get("display_name") or "")[:80],
        "display_name_plural": str(saida.get("display_name_plural") or "")[:80],
        "noun": str(saida.get("noun") or "")[:40],
        "prompt_rules": str(saida.get("prompt_rules") or "")[:MAX_PROMPT_RULES],
        "ruido": tokens(saida.get("ruido"))[:40],
        "acompanha": tokens(saida.get("acompanha"))[:40],
        "sinonimos": dict(list(sinonimos.items())[:40]),
    }


def _pedido_de_sugestao(produto: str) -> str:
    """O texto que descreve o perfil a ser escrito.

    UMA funcao, dois consumidores: a rota que chama o pool de IA e a que
    devolve o mesmo texto para o dono colar em outra IA quando a cota daqui
    acabar. Duas versoes divergiriam, e o dia em que a colada produzisse um
    formato diferente do que o bot espera seria um dia perdido procurando o
    erro no lugar errado.

    O perfil generico entra como MOLDE, e nao como texto a copiar: `prompt_rules`
    dele e o que ja prova funcionar sem catalogo (T1.6), e mostrar o formato
    certo vale mais que qualquer instrucao sobre formato.
    """
    modelo = get_profile("generico")
    return (
        "Voce configura um robo que garimpa oportunidades de revenda no "
        "Wallapop, Espanha.\n"
        "Ele agrupa anuncios do MESMO produto para calcular um preco mediano "
        "de referencia, e o erro mais caro e o mesmo produto virar dois "
        "grupos por causa de grafia diferente.\n\n"
        f"Produto a configurar: {sanitize_for_prompt(produto, 80)}\n\n"
        "Responda em JSON, com exatamente estas chaves:\n"
        "- `display_name`: o nome do produto, como aparece na tela.\n"
        "- `display_name_plural`: o mesmo nome no plural.\n"
        "- `noun`: como chamar este produto numa frase (ex.: relogio, teclado).\n"
        "- `prompt_rules`: as regras que o extrator vai ler. Diga o que e `modelo` "
        "(o produto comercial COM a geracao ou a versao) e o que e `variante` (SO a "
        "configuracao que muda o preco dentro do mesmo modelo). Use o exemplo do "
        "fim como MOLDE de formato e de tom.\n"
        "- `ruido`: lista de palavras que aparecem no anuncio deste produto e NAO "
        "ajudam a identifica-lo (acessorio, condicao, propaganda). Nao repita as "
        "obvias de qualquer anuncio (nuevo, usado, precintado), que o robo ja "
        "conhece. UMA PALAVRA por item: escreva \"sin\" e \"lector\" em itens "
        "separados, nunca \"sin lector\".\n"
        "- `acompanha`: lista do que vem JUNTO na venda e nao e o produto (caja, "
        "cargador, factura). Uma palavra por item, pela mesma regra: \"cable\" "
        "e \"usb\", nunca \"cable usb-c\".\n"
        "- `sinonimos`: lista de objetos {\"de\": ..., \"para\": ...} com grafias "
        "diferentes do mesmo nome. Aqui cada lado PODE ter mais de uma palavra "
        "(\"iwatch\" -> \"apple watch\"), e o lado `de` tem que cobrir a frase "
        "inteira que ele normaliza: \"reloj apple\" deixaria o \"watch\" de "
        "\"reloj apple watch\" sobrando e duplicado.\n\n"
        "Exemplo de `prompt_rules` de um perfil que funciona:\n"
        f"{modelo.prompt_rules}\n"
    )


@router.get("/profiles/sugestao/pedido")
def pedido_de_sugestao(produto: str = ""):
    """O mesmo pedido, em texto, para colar em outra IA.

    Existe para o dia em que a cota do bot acabar: o dono copia isto, cola no
    Gemini pela web e traz a resposta de volta para o formulario. Nao gasta
    requisicao nenhuma, entao nao tem cooldown nem freio de orcamento.
    """
    return {"pedido": _pedido_de_sugestao(produto or "ESCREVA AQUI O PRODUTO")}


@router.post("/profiles/sugestao")
def sugerir_profile(request: Request, body: SugestaoIn):
    """Pede ao pool de IA um rascunho de perfil, para o dono revisar e criar.

    O que volta e DADO validado por schema, que preenche o formulario. Nada e
    gravado aqui, e nada do que o modelo escreve e executado: o dono confere no
    fim, olhando o formulario, antes de `POST /profiles`.

    `chain_analyze` (a cadeia de VOLUME, 500 requisicoes/dia) e usada de
    proposito, e nao `chain_confirm` (20/dia, a cadeia premium que confirma
    negocio de verdade): gastar uma requisicao escassa num botao de formulario
    tiraria uma confirmacao de um negocio real. `complete_json` ja tenta cada
    modelo da cadeia UMA vez e passa para o proximo (nao ha retentativa por
    modelo nesta base), que e o mesmo efeito do `attempts=1` da OLX.
    """
    from app.ai.providers import AllProvidersExhausted, MalformedResponse

    produto = (body.produto or "").strip()
    if len(produto) < 3:
        raise HTTPException(400, "Diga que produto e, com pelo menos 3 letras.")
    if len(produto) > 80:
        raise HTTPException(400, "Nome de produto longo demais.")

    agora = time.monotonic()
    ultima = request.app.state.sugestao_last or 0.0
    if agora - ultima < SUGESTAO_COOLDOWN_SECONDS:
        faltam = int(SUGESTAO_COOLDOWN_SECONDS - (agora - ultima)) + 1
        raise HTTPException(
            429, f"Aguarde {faltam}s antes de pedir outra sugestao.")

    pool = _pool_atual(request)
    chain = pool.chain_analyze
    if not chain:
        raise HTTPException(
            503, "A IA nao esta configurada. Cadastre a chave em Sistema.")

    prompt = _pedido_de_sugestao(produto)
    try:
        saida, _modelo = pool.complete_json(
            chain,
            "Voce configura perfis de produto para um robo de garimpo no "
            "Wallapop. Responda so com o JSON pedido, nada mais.",
            prompt,
            response_schema=SUGESTAO_SCHEMA,
        )
    except AllProvidersExhausted as exc:
        raise HTTPException(429, "A cota de IA de hoje acabou. Tente amanha.") from exc
    except MalformedResponse as exc:
        raise HTTPException(
            503, f"A IA nao respondeu no formato esperado ({exc}).") from exc

    if not isinstance(saida, dict):
        raise HTTPException(503, "A IA respondeu fora do formato esperado.")
    request.app.state.sugestao_last = agora
    return _normalizar_sugestao(saida)


@router.post("/profiles/sugestao/colar")
def colar_sugestao(body: ColarIn):
    """A volta do caminho que `/sugestao/pedido` abriu: o JSON de outra IA.

    O dono copia o pedido, leva a outra IA pela web e traz a resposta. Sem
    isto ele transcreve varios campos a mao, convertendo a lista de
    `{de, para}` para linhas e os arrays para texto com virgula, que e
    justamente onde se erra.

    Nao chama IA nenhuma, nao gasta cota e nao tem cooldown, pelo mesmo motivo
    de `/sugestao/pedido`: esta rota existe para quando a cota daqui acabou.

    O que sai e o MESMO dicionario de `POST /profiles/sugestao`, pela mesma
    funcao, e nada e gravado: quem cria continua sendo o dono, olhando o
    formulario.
    """
    texto = (body.texto or "").strip()
    if not texto:
        raise HTTPException(400, "Cole a resposta da IA no campo.")
    if len(texto) > MAX_TEXTO_COLADO:
        raise HTTPException(
            400,
            f"Texto colado grande demais ({len(texto)} caracteres). Cole so o "
            "JSON da resposta.")

    # A interface web de outra IA entrega o JSON cercado por ```json e as
    # vezes com uma frase antes ou depois. Recortar do primeiro `{` ao ultimo
    # `}` e o que atravessa os tres casos sem depender do modelo se comportar.
    inicio, fim = texto.find("{"), texto.rfind("}")
    if inicio == -1 or fim <= inicio:
        raise HTTPException(
            400,
            "Nao achei um JSON no que voce colou. Cole a RESPOSTA da IA (o "
            "texto que comeca com '{'), e nao o pedido.")
    try:
        saida = json.loads(texto[inicio:fim + 1])
    except ValueError as exc:
        # O erro do parser sozinho manda o dono procurar virgula errada num
        # texto que talvez nem seja a resposta: o proprio pedido tem chaves
        # dentro (o exemplo de `sinonimos`), entao cola-lo por engano cai aqui
        # e nao no teste de campo obrigatorio mais abaixo.
        raise HTTPException(
            400,
            f"O JSON colado esta quebrado ({exc}). Confira se e mesmo a "
            "RESPOSTA da IA, e nao o pedido que voce copiou para mandar a "
            "ela.") from exc
    if not isinstance(saida, dict):
        raise HTTPException(400, "O JSON colado nao e um objeto com os campos do perfil.")
    # Sem nenhum dos dois campos obrigatorios, o mais provavel e ter colado
    # outra coisa (o pedido, um JSON de outra conversa). Dizer isso vale mais
    # que preencher o formulario com varios campos vazios.
    if not saida.get("display_name") and not saida.get("prompt_rules"):
        raise HTTPException(
            400,
            "O JSON colado nao tem `display_name` nem `prompt_rules`. Confira "
            "se e mesmo a resposta ao pedido do perfil.")
    return _normalizar_sugestao(saida)


def _blocos_json_para_texto(bruto_json: str | None) -> str:
    """A coluna CRUA de `prompt_blocks` (JSON), de volta ao texto do
    formulario ('gatilho | texto', um por linha).

    Le o JSON direto, e NUNCA por `overrides.compilar_blocos`: aquela funcao
    tem o efeito colateral de acrescentar a `_erros` a cada chamada (para o
    painel mostrar o gatilho que nao compilou), e chama-la de novo so para
    formatar o textarea duplicaria a mesma mensagem de erro a cada carga da
    pagina.
    """
    if not bruto_json:
        return ""
    try:
        itens = json.loads(bruto_json)
    except (TypeError, ValueError):
        return ""
    if not isinstance(itens, list):
        return ""
    linhas = [f"{item['gatilho']} | {item['texto']}" for item in itens
             if isinstance(item, dict) and item.get("gatilho") and item.get("texto")]
    return "\n".join(linhas)


def _parse_blocos(texto: str) -> list[dict]:
    """Um bloco por linha, 'gatilho | texto'. Linha sem '|' e ignorada.

    O separador e o ULTIMO '|' da linha (`rpartition`, nao `partition`): um
    gatilho de alternacao regex tem pipe DENTRO dele ("iphone 13|iphone 14"),
    e cortar no PRIMEIRO truncaria o gatilho ali e arrastaria o resto da
    alternacao para dentro do texto do bloco, em silencio (o gatilho truncado
    ainda compila como regex valida, entao nada acusaria o erro). O texto do
    bloco em si nao costuma ter '|' (e prosa curta para o prompt), entao o
    ultimo separador e o corte certo na esmagadora maioria dos casos.

    A validacao de verdade (o gatilho compila como regex?) acontece na
    LEITURA (`app.products.overrides.compilar_blocos`), nunca aqui: um
    gatilho que nao compila vira erro visivel no painel sem derrubar o
    perfil, e duplicar a checagem aqui so criaria duas fontes de verdade
    sobre a mesma pergunta ("isto compila?").
    """
    blocos = []
    for linha in (texto or "").splitlines():
        if "|" not in linha:
            continue
        gatilho, _, corpo = linha.rpartition("|")
        gatilho, corpo = gatilho.strip(), corpo.strip()
        if gatilho and corpo:
            blocos.append({"gatilho": gatilho, "texto": corpo})
    return blocos


def _perfis_de_codigo_com_saude(s, saude: dict, todos_erros: dict) -> list[dict]:
    """Um item por perfil DE CODIGO, ja achatado para o template: o efetivo,
    os campos CRUS da sobreposicao (para o formulario mostrar exatamente o
    que esta gravado, nunca o valor herdado do codigo, senao salvar sem
    mexer em nada congelaria o valor do codigo como override permanente), a
    saude e os erros de compilacao.
    """
    linhas = {
        linha.profile_key: linha
        for linha in s.execute(select(ProfileOverride)).scalars().all()
    }
    itens = []
    for codigo in perfis_de_codigo():
        linha = linhas.get(codigo.key)
        itens.append({
            "key": codigo.key,
            "efetivo": get_profile(codigo.key),
            "codigo": codigo,
            "tem_override": linha is not None,
            "display_name": (linha.display_name or "") if linha else "",
            "display_name_plural": (linha.display_name_plural or "") if linha else "",
            "example_url": (linha.example_url or "") if linha else "",
            "prompt_rules": (linha.prompt_rules or "") if linha else "",
            "ref_price_floor_eur": (
                linha.ref_price_floor_eur
                if linha is not None and linha.ref_price_floor_eur is not None else ""),
            "blocos_texto": _blocos_json_para_texto(
                linha.prompt_blocks) if linha is not None else "",
            "saude": saude.get(codigo.key, {}),
            "erros": todos_erros.get(codigo.key, []),
        })
    return itens


@router.get("/profiles")
def profiles_page(request: Request, msg: str = ""):
    with _sf(request)() as s:
        overrides.talvez_recarregar(s)
        criados = s.execute(
            select(CustomProfile).order_by(CustomProfile.key)).scalars().all()
        saude = overrides.saude(s)
        todos_erros = overrides.erros()
        de_codigo = _perfis_de_codigo_com_saude(s, saude, todos_erros)
    return templates.TemplateResponse(
        request=request, name="perfis.html",
        context={"msg": msg, "criados": criados, "de_codigo": de_codigo,
                 "saude_criados": saude, "erros_criados": todos_erros})


@router.post("/profiles/{key}/override")
def salvar_override(request: Request, key: str,
                    display_name: str = Form(""),
                    display_name_plural: str = Form(""),
                    example_url: str = Form(""),
                    prompt_rules: str = Form(""),
                    ref_price_floor_eur: str = Form(""),
                    prompt_blocks: str = Form("")):
    """Grava a diferenca de um perfil DE CODIGO. Campo em branco = usa o
    valor do codigo (`app.products.overrides._sobrepor` ignora nulo/vazio)."""
    if not _profile_key_valida(key) or key not in {p.key for p in perfis_de_codigo()}:
        return _redirect("/profiles", f"Perfil de codigo desconhecido: {key}")
    if prompt_rules and len(prompt_rules) > MAX_PROMPT_RULES:
        return _redirect(
            "/profiles",
            f"As regras tem {len(prompt_rules)} caracteres, e o limite e "
            f"{MAX_PROMPT_RULES}.")
    piso = None
    bruto_piso = ref_price_floor_eur.strip()
    if bruto_piso:
        try:
            piso = int(bruto_piso)
        except ValueError:
            return _redirect("/profiles",
                             "O piso de preco precisa ser um numero inteiro.")
        if piso < 0:
            return _redirect("/profiles", "O piso de preco nao pode ser negativo.")
    blocos = _parse_blocos(prompt_blocks)
    with _sf(request)() as s:
        linha = s.get(ProfileOverride, key)
        if linha is None:
            linha = ProfileOverride(profile_key=key)
            s.add(linha)
        linha.display_name = display_name.strip() or None
        linha.display_name_plural = display_name_plural.strip() or None
        linha.example_url = example_url.strip() or None
        linha.prompt_rules = prompt_rules.strip() or None
        linha.ref_price_floor_eur = piso
        linha.prompt_blocks = json.dumps(blocos, ensure_ascii=False) if blocos else None
        linha.updated_at = utcnow()
        s.commit()
        # A propria requisicao ja responde com o perfil novo (o proximo GET
        # /profiles), em vez de esperar o intervalo de checagem do worker.
        overrides.limpar_cache()
        overrides.talvez_recarregar(s)
    return _redirect("/profiles", f"Perfil '{key}' atualizado.")


@router.post("/profiles/{key}/override/apagar")
def apagar_override(request: Request, key: str):
    """Apaga a sobreposicao inteira: o perfil volta a ser o do codigo."""
    with _sf(request)() as s:
        linha = s.get(ProfileOverride, key)
        if linha is not None:
            s.delete(linha)
            s.commit()
        overrides.limpar_cache()
        overrides.talvez_recarregar(s)
    return _redirect("/profiles", f"Perfil '{key}' voltou ao padrao do codigo.")


@router.post("/profiles")
def criar_profile(request: Request, body: PerfilNovoIn):
    """Cria um perfil rodando sobre o motor declarativo, sem codigo novo.

    O perfil nasce VAZIO de acervo: o anuncio guarda o `profile_key` de quem o
    coletou e nunca e reclassificado, entao os anuncios que ja existem em
    outro perfil nao migram para ca.
    """
    key = (body.key or "").strip().lower()
    motivo = key_invalida(key)
    if motivo:
        raise HTTPException(400, f"Identificador invalido: {motivo}")
    if not (body.display_name or "").strip():
        raise HTTPException(400, "O perfil precisa de um nome.")
    if body.prompt_rules and len(body.prompt_rules) > MAX_PROMPT_RULES:
        raise HTTPException(
            400,
            f"As regras tem {len(body.prompt_rules)} caracteres, e o limite e "
            f"{MAX_PROMPT_RULES}.")
    if body.ref_price_floor_eur is not None and body.ref_price_floor_eur < 0:
        raise HTTPException(400, "O piso de preco nao pode ser negativo.")

    with _sf(request)() as s:
        if s.get(CustomProfile, key) is not None:
            raise HTTPException(409, f"Ja existe um perfil com o identificador '{key}'.")
        s.add(CustomProfile(
            key=key,
            display_name=body.display_name.strip(),
            display_name_plural=(body.display_name_plural or "").strip() or None,
            noun=(body.noun or "").strip() or None,
            prompt_rules=body.prompt_rules,
            # Normalizado na ESCRITA, e nao so na leitura, para o painel
            # mostrar o que de fato vale. `declarativo.montar` normaliza de
            # novo ao montar o perfil, e e essa segunda passada que cura o que
            # ja esta gravado torto (nenhuma migracao faz isso).
            sinonimos=json.dumps(mapa_de_sinonimos(body.sinonimos), ensure_ascii=False),
            ruido=json.dumps(tokens(body.ruido), ensure_ascii=False),
            acompanha=json.dumps(tokens(body.acompanha), ensure_ascii=False),
            ref_price_floor_eur=body.ref_price_floor_eur,
            example_url=(body.example_url or "").strip() or None,
        ))
        s.commit()
        # Sem isto o perfil so ficaria USAVEL (get_profile resolvendo,
        # aparecendo no <select> de busca) quando o worker rodasse o proximo
        # ciclo: a propria requisicao de criacao ja aplica o registro efetivo
        # (T1.21, mesmo padrao de `salvar_override`/`apagar_override`).
        overrides.limpar_cache()
        overrides.talvez_recarregar(s)
    return {"ok": True, "key": key}
