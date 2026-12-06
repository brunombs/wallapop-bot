"""Rotas do dashboard. Todas sincronas (FastAPI roda em threadpool)."""
from __future__ import annotations

import json
import re
import logging
import time
from collections import Counter
from datetime import datetime
from pathlib import Path
from urllib.parse import quote

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import RedirectResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy import delete, func, select, update

from app import busca_local, espaco, limites
from app.apagar_busca import apagar_busca, ids_da_familia
from app.ai.extract import SEM_MOTIVO_DECLARADO
from app.ai.portao import no_alvo
from app.api.glossario import dica, ha
from app.config_dinamica import ENV_DE_CAMPO, config_efetiva, origens
from app.db import devolver_paginas, utcnow
from app.models import (
    Analysis,
    Listing,
    ListingSearch,
    Notification,
    PricePoint,
    ProviderState,
    Search,
)
from app.preferencias import CONJUNTOS
from app.products import all_profiles, get_profile
from app.products import overrides
from app.settings_store import get_setting, set_setting, set_settings
from app.telegram import (
    _topico_de_setting,
    defeitos_extraidos,
    resolve_route,
    send_test,
)
from app.telegram_topicos import chat_e_forum, criar_topico, fechar_topico
from app.wallapop.client import WallapopClient, WallapopError
from app.wallapop.urlmap import (
    centro,
    params_for_sweep,
    search_url_to_params,
)
from app.worker import run_backup, watchdog_stale

router = APIRouter()
templates = Jinja2Templates(directory=str(Path(__file__).parent / "templates"))
# icone "?" com explicacao e "ha 3 min" disponiveis em todo template
templates.env.globals["dica"] = dica
templates.env.globals["conjuntos_de_regras"] = CONJUNTOS
templates.env.filters["ha"] = ha


def _mil(n) -> str:
    """Contagem curta: 950, 12,3 mil, 1,2 mi (tokens no Status)."""
    n = int(n or 0)
    if n < 1000:
        return str(n)
    if n < 1_000_000:
        return f"{n / 1000:.1f} mil".replace(".", ",")
    return f"{n / 1_000_000:.1f} mi".replace(".", ",")


templates.env.filters["mil"] = _mil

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


def _batida_mais_velha(app) -> tuple[str | None, datetime | None]:
    """O laco com a batida mais antiga (worker ou IA) e quando ela foi.

    Com dois lacos (onda 9), olhar so o worker deixava a IA travada com o
    painel dizendo "saudavel".
    """
    lacos = [("worker", app.state.worker),
             ("ia", getattr(app.state, "laco_ia", None))]
    batidas = [(nome, getattr(laco, "last_loop_at", None)
                if nome == "worker" else laco.last_beat_at)
               for nome, laco in lacos if laco is not None]
    batidas = [(nome, quando) for nome, quando in batidas if quando is not None]
    if not batidas:
        return None, None
    return min(batidas, key=lambda par: par[1])


@router.get("/health")
def health(request: Request):
    worker = request.app.state.worker
    laco_ia = getattr(request.app.state, "laco_ia", None)
    now = utcnow()
    nome, batida = _batida_mais_velha(request.app)
    stale = int((now - batida).total_seconds()) if batida is not None else None
    worker_alive = bool(worker is not None and worker.is_alive()
                        and (laco_ia is None or laco_ia.is_alive()))
    worker_stale = bool(worker is not None and watchdog_stale(batida, now))
    return {"ok": worker_alive and not worker_stale,
            "worker_alive": worker_alive,
            "seconds_since_last_loop": stale,
            "laco_mais_atrasado": nome}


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
    # quem ja tem local viva (nao arquivada) nao ganha o botao de novo
    com_local = {x.origem_id for x in searches if x.origem_id is not None}
    raios = {x.id: busca_local.raio_de(x.api_params)
             for x in searches if x.origem_id is not None}
    return templates.TemplateResponse(
        request=request, name="searches.html",
        context={"msg": msg, "searches": searches, "perfis": all_profiles(),
                 "com_local": com_local, "raios": raios,
                 "raio_padrao": busca_local.RAIO_PADRAO_KM,
                 "intervalo_local": busca_local.INTERVALO_PADRAO_MIN})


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
                  profile_key: str = Form(""),
                  teto_eur: str = Form(""), margem_pct: int = Form(25),
                  variantes_permitidas: str = Form(""),
                  regras: str = Form(""),
                  bloquear_vendedor_suspeito: bool = Form(False),
                  sensor: bool = Form(False), notify_backlog: bool = Form(False)):
    # Sem padrao de proposito: busca de iPhone que nasce "generica" e sem
    # variantes alerta qualquer modelo abaixo do teto (26/11/2026).
    if not profile_key:
        return _redirect("/searches",
                         "Escolha o tipo de produto. A busca nao foi criada.")
    if not _profile_key_valida(profile_key):
        return _redirect("/searches", f"Tipo de produto desconhecido: {profile_key}")
    if regras and regras not in CONJUNTOS:
        return _redirect("/searches", f"Conjunto de regras desconhecido: {regras}")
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
                       regras=regras,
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


@router.post("/searches/{search_id}/local")
def create_local_search(
        request: Request, search_id: int, name: str = Form(...),
        raio_km: str = Form(str(busca_local.RAIO_PADRAO_KM)),
        teto_eur: str = Form(""),
        interval_minutes: int = Form(busca_local.INTERVALO_PADRAO_MIN)):
    """Cria a irma local de uma busca: mesmo produto, preso ao raio de casa.

    E um retrato: editar a origem depois nao muda a local.
    """
    raio = busca_local.raio_valido(raio_km)
    if raio is None:
        return _redirect("/searches", f"Raio invalido: {raio_km} (km)")
    try:
        teto = _teto_do_form(teto_eur)
    except ValueError:
        return _redirect("/searches", f"Teto invalido: {teto_eur}")
    with _sf(request)() as s:
        origem = s.get(Search, search_id)
        recusa = _recusa_da_local(s, origem)
        if recusa:
            return _redirect("/searches", recusa)
        lat, lon = centro(config_efetiva(s, request.app.state.cfg))
        try:
            params = busca_local.params_locais(
                json.loads(origem.api_params), raio, lat, lon)
        except (ValueError, TypeError, AttributeError):
            return _redirect("/searches",
                             "Os parametros da busca de origem estao ilegiveis.")
    try:
        items, _token = _client(request).search_page(
            params_for_sweep(params, incremental=True))
    except (ValueError, WallapopError) as exc:
        return _redirect("/searches", f"Erro: {exc}")
    with _sf(request)() as s:
        origem = s.get(Search, search_id)
        # de novo: um duplo clique passa pela guarda antes de a primeira gravar
        recusa = _recusa_da_local(s, origem)
        if recusa:
            return _redirect("/searches", recusa)
        local = Search(
            origem_id=origem.id, name=name.strip(),
            url=busca_local.url_com_raio(origem.url, raio),
            api_params=json.dumps(params, ensure_ascii=False),
            chat_id=origem.chat_id, min_score=origem.min_score,
            interval_minutes=min(max(interval_minutes, 1), 525_600),
            price_drop_pct=origem.price_drop_pct,
            profile_key=origem.profile_key, teto_eur=teto,
            margem_pct=origem.margem_pct,
            variantes_permitidas=origem.variantes_permitidas,
            regras=origem.regras,
            bloquear_vendedor_suspeito=origem.bloquear_vendedor_suspeito,
            # perto de casa sao poucos anuncios: o que ja existe tambem avisa
            notify_enabled=True, notify_backlog=True)
        s.add(local)
        s.commit()
        local_id = local.id
    _abrir_topico_da_busca(_sf(request), local_id)
    return _redirect("/searches",
                     f"Busca local criada ({raio} km), {len(items)} anuncios "
                     f"de hoje na previa. Baseline comeca no proximo ciclo.")


def _recusa_da_local(session, origem: Search | None) -> str | None:
    if origem is None or origem.archived:
        return "Busca nao encontrada."
    if origem.origem_id is not None:
        return "Esta busca ja e local."
    existente = session.execute(select(Search.id).where(
        Search.origem_id == origem.id,
        Search.archived.is_(False))).scalars().first()
    if existente is not None:
        return "Esta busca ja tem uma versao local."
    return None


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


@router.post("/searches/{search_id}/apagar")
def apagar_search(request: Request, search_id: int,
                  topico: str = Form("apagar")):
    """Apaga a busca DE VEZ, com os dados que so ela usa (`app.apagar_busca`).

    Diferente de arquivar, nao tem volta. O topico segue as mesmas guardas de
    `_topico_a_fechar`; o padrao aqui e "apagar", porque quem apaga a busca
    quer o rastro todo fora.
    """
    with _sf(request)() as s:
        if s.get(Search, search_id) is None:
            return _redirect("/searches", "Busca nao encontrada.")
        familia = ids_da_familia(s, search_id)
        # Marca a familia como arquivada ANTES de resolver os topicos: assim
        # uma irma da familia no mesmo topico nao conta como "outra busca
        # viva" e nao segura o encerramento. Vai no mesmo commit do apagar.
        buscas = [s.get(Search, i) for i in familia]
        for b in buscas:
            b.archived = True
            b.active = False
        s.flush()
        alvos = set()
        if topico != "manter":
            for b in buscas:
                alvo = _topico_a_fechar(s, b)
                if alvo:
                    alvos.add(alvo)
        token = get_setting(s, "telegram_token")
        nome = buscas[0].name
        r = apagar_busca(s, search_id)
        devolver_paginas(s)
    # Depois do commit e fora da sessao: rede nunca dentro de transacao aberta.
    encerrados = 0
    for chat, top in sorted(alvos):
        if not token:
            break
        try:
            encerrados += bool(fechar_topico(token, chat, top,
                                             apagar=(topico == "apagar")))
        except Exception:
            log.exception("Falha ao encerrar o topico %s", (chat, top))
    recado = (f"Busca \"{nome}\" apagada"
              + (f" (com {r.buscas - 1} versao local)" if r.buscas > 1 else "")
              + f": {r.anuncios} anuncios, {r.analises} analises, "
                f"{r.avisos} avisos e {r.vendedores} vendedores removidos.")
    if encerrados:
        recado += " Topico " + ("apagado." if topico == "apagar"
                                else "arquivado no forum.")
    elif alvos:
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
                  regras: str | None = Form(None),
                  bloquear_vendedor_suspeito: bool = Form(False),
                  sensor: bool = Form(False), notify_backlog: bool = Form(False),
                  telegram_topic_id: str = Form(""),
                  raio_km: str | None = Form(None)):
    if not _profile_key_valida(profile_key):
        return _redirect("/searches", f"Tipo de produto desconhecido: {profile_key}")
    if regras and regras not in CONJUNTOS:
        return _redirect("/searches", f"Conjunto de regras desconhecido: {regras}")
    if margem_pct is not None and not 0 <= margem_pct <= 100:
        return _redirect("/searches",
                         f"Margem invalida: {margem_pct} (use 0 a 100)")
    try:
        teto = _teto_do_form(teto_eur) if teto_eur is not None else None
    except ValueError:
        return _redirect("/searches", f"Teto invalido: {teto_eur}")
    raio = None
    if raio_km is not None:
        raio = busca_local.raio_valido(raio_km)
        if raio is None:
            return _redirect("/searches", f"Raio invalido: {raio_km} (km)")
    with _sf(request)() as s:
        search = s.get(Search, search_id)
        if search is None:
            return _redirect("/searches", "Busca nao encontrada.")
        if (raio is not None and search.origem_id is not None
                and busca_local.raio_de(search.api_params)):
            _muda_o_raio(search, raio)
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
        if regras is not None:
            search.regras = regras
        # A trava do envio nao e mais campo do formulario: ela vem da URL
        # (`is_shippable` nos parametros, ver `Search.exige_envio`).
        # Caixa comum (`Form(False)`): o formulario da busca sempre manda o
        # estado inteiro desta caixa, entao ausente E "desmarcada".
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


def _muda_o_raio(search: Search, raio: int) -> None:
    if busca_local.raio_de(search.api_params) == str(raio):
        return
    params = json.loads(search.api_params)
    params["distance_in_km"] = str(raio)
    search.api_params = json.dumps(params, ensure_ascii=False)
    search.url = busca_local.url_com_raio(search.url, raio)
    # o token de paginacao guardado ainda descreve o raio antigo
    search.full_sweep_cursor = None
    search.incremental_sweep_cursor = None


def price_svg(points: list[tuple[datetime, float]],
              width: int = 600, height: int = 140) -> str:
    if len(points) < 2:
        return ""
    prices = [price for _dt, price in points]
    low, high = min(prices), max(prices)
    span = (high - low) or 1.0
    margem_x, margem_y = 12, 22
    step = (width - 2 * margem_x) / (len(points) - 1)
    coords = []
    for index, (_dt, price) in enumerate(points):
        x = margem_x + index * step
        y = height - margem_y - (price - low) / span * (height - 2 * margem_y)
        coords.append((x, y, price))
    pontos = " ".join(f"{x:.0f},{y:.0f}" for x, y, _p in coords)
    # bolinha em cada observacao e o preco escrito na primeira e na ultima
    bolinhas = "".join(f'<circle cx="{x:.0f}" cy="{y:.0f}" r="3.5" fill="currentColor"/>'
                       for x, y, _p in coords)
    (x0, y0, p0), (x1, y1, p1) = coords[0], coords[-1]
    rotulos = (f'<text x="{x0:.0f}" y="{y0 - 8:.0f}" font-size="12">{p0:.0f}€</text>'
               f'<text x="{x1:.0f}" y="{y1 - 8:.0f}" font-size="12" '
               f'text-anchor="end">{p1:.0f}€</text>')
    return (f'<svg class="chart" viewBox="0 0 {width} {height}" '
            f'width="100%" height="{height}">'
            f'<polyline points="{pontos}"/>{bolinhas}{rotulos}</svg>')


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
    analyses_view = [{"a": a, "defects": defeitos_extraidos(a)}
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


# Campos do Telegram editaveis no painel, com o nome que a mensagem de
# "salvo" usa. Moram so na tabela `settings` (nao ha .env para eles).
CAMPOS_TELEGRAM = {
    "telegram_token": "token do bot",
    "telegram_chat_id": "chat do forum principal",
    "telegram_topic_id": "topico global",
    "error_chat_id": "chat de ops",
    "error_topic_id": "topico de alarmes",
    "rotina_topic_id": "topico de rotina",
}

# Nome de cada campo de IA na mensagem de "salvo".
ROTULOS_IA = {
    "gemini_api_key": "chave do Gemini",
    "gemini_analyze_models": "cadeia de analise",
    "center_lat": "latitude do centro",
    "center_lon": "longitude do centro",
}

# Espaco em disco: so leitura no painel (vem do banco ou do env).
CAMPOS_ESPACO = {
    "teto_banco_mb": "Teto do banco (MB)",
    "alerta_banco_mb": "Alerta do banco (MB)",
    "retencao_dias": "Retencao (dias)",
    "poda_payload_dias": "Poda de payload (dias)",
}


def _cotas_das_cadeias(session, cfg) -> tuple[list[dict], str | None]:
    """Uso de hoje SO dos modelos das cadeias que valem agora.

    Le a config efetiva (banco por cima do .env), e nao o pool do worker: o
    worker so reconstroi o pool no ciclo seguinte, que pode demorar minutos, e
    a tabela continuava mostrando modelos que ninguem mais chama logo depois
    de o dono trocar a cadeia. Modelo que so sobrou em `provider_state` nunca
    aparece. Devolve (linhas, erro); erro e a cadeia torta gravada no banco.
    """
    from app.ai.providers import ProviderPool, dia_da_cota, uso_de_ia_hoje

    pool = ProviderPool(cfg, None)
    try:
        cadeias = (("analise", pool.chain_analyze),)
    except ValueError as exc:
        return [], str(exc)
    linhas: dict[str, dict] = {}
    for rotulo, chain in cadeias:
        for spec in chain:
            linha = linhas.setdefault(spec.name, {
                "model": spec.name, "provider": spec.provider, "rpd": spec.rpd,
                "interval_s": spec.interval_s, "pensamento": spec.pensamento,
                "cadeias": [], "dia": dia_da_cota(spec.provider), "used": 0})
            if rotulo not in linha["cadeias"]:
                linha["cadeias"].append(rotulo)
    uso = uso_de_ia_hoje(session, {nome: linha["provider"]
                                   for nome, linha in linhas.items()})
    for linha in linhas.values():
        state = session.get(ProviderState, linha["model"])
        if state is not None and state.day == linha["dia"]:
            linha["used"] = state.used
        # o que as requisicoes gastas RENDERAM (ok x falha, com o motivo)
        linha["uso"] = uso.get(linha["model"])
    return list(linhas.values()), None


@router.get("/system")
def system_page(request: Request, msg: str = ""):
    with _sf(request)() as s:
        cfg = config_efetiva(s, request.app.state.cfg)
        origem_bruta = origens(s, request.app.state.cfg)
        origem_ia = {campo: ROTULOS_ORIGEM[valor]
                    for campo, valor in origem_bruta.items()}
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
        # Nada oculto (fase de desenvolvimento, painel atras do Tailscale): o
        # valor que vale aparece inteiro, com a procedencia ao lado.
        telegram = {}
        for campo in CAMPOS_TELEGRAM:
            valor = get_setting(s, campo)
            telegram[campo] = {
                "valor": valor,
                "origem": ROTULOS_ORIGEM["painel" if valor.strip() else None]}
        espaco_cfg = [{"rotulo": rotulo, "valor": getattr(cfg, campo),
                       "origem": origem_ia[campo],
                       "bruto": origem_bruta[campo],
                       "env": ENV_DE_CAMPO[campo]}
                      for campo, rotulo in CAMPOS_ESPACO.items()]
        quotas, erro_cadeia = _cotas_das_cadeias(s, cfg)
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
                 "quotas": quotas, "erro_cadeia": erro_cadeia,
                 "telegram": telegram, "backups": backups,
                 "cfg": cfg, "origem_ia": origem_ia,
                 "origem_bruta": origem_bruta, "espaco_cfg": espaco_cfg})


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
        quotas, erro_cadeia = _cotas_das_cadeias(s, cfg)
        perfis = _perfis_com_saude(s)
    worker = request.app.state.worker
    heartbeat_idade_s = None
    _laco, batida = _batida_mais_velha(request.app)
    if batida is not None:
        heartbeat_idade_s = int((agora - batida).total_seconds())
    return templates.TemplateResponse(
        request=request, name="status.html",
        context={"msg": msg, "buscas": buscas, "fila": fila, "freio": freio,
                 "banco": banco, "recusas": recusas,
                 "fora_catalogo": fora_catalogo, "sem_chave": sem_chave,
                 "quotas": quotas,
                 "erro_cadeia": erro_cadeia, "perfis": perfis,
                 "heartbeat_idade_s": heartbeat_idade_s,
                 "worker_vivo": bool(worker is not None and worker.is_alive())})


async def _formulario(request: Request) -> dict[str, str]:
    """O POST inteiro como dict de texto.

    Cada secao do /system tem o proprio formulario e o proprio Salvar. Campo
    ausente no POST e de outra secao: nunca vira "apague". Os `orig_<campo>`
    escondidos trazem o valor que a pagina mostrou ao abrir (ver `_intocado`).
    """
    form = await request.form()
    return {chave: valor for chave, valor in form.items()
            if isinstance(valor, str)}


def _intocado(form: dict[str, str], campo: str, valor: str,
              normalizar=lambda v: v.strip()) -> bool:
    """O dono nao mexeu no campo: o valor enviado e o que a pagina mostrou.

    Caso real (23/11/2026): uma aba aberta havia horas regravou os topicos de
    ops com valores velhos por cima dos novos, porque o Salvar mandava a secao
    inteira. Campo que o dono nao tocou nao e gravado, mesmo que o banco tenha
    mudado depois de a pagina abrir. Sem `orig_*` (cliente antigo, teste), o
    campo conta como alterado.
    """
    orig = form.get(f"orig_{campo}")
    return orig is not None and normalizar(orig) == valor


def _lista_do_que_salvou(rotulos: list[str]) -> str:
    return ", ".join(rotulos[:-1]) + " e " + rotulos[-1] if len(rotulos) > 1 \
        else rotulos[0]


@router.post("/system/telegram")
def save_telegram(request: Request, form: dict = Depends(_formulario)):
    salvos = []
    with _sf(request)() as s:
        for campo, rotulo in CAMPOS_TELEGRAM.items():
            if campo not in form:
                continue  # campo de outra secao
            valor = form[campo].strip()
            if _intocado(form, campo, valor):
                continue
            if campo == "telegram_token" and not valor:
                continue  # token em branco nunca apaga o salvo
            if valor == get_setting(s, campo).strip():
                continue
            set_setting(s, campo, valor)
            salvos.append(rotulo)
        s.commit()
    if not salvos:
        return _redirect("/system", "Nada mudou no Telegram: nenhum campo "
                                    "desta secao foi alterado.")
    return _redirect("/system", f"Salvo no Telegram: {_lista_do_que_salvou(salvos)}.")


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
            center_lat: str | None = Form(None),
            center_lon: str | None = Form(None),
            form: dict = Depends(_formulario)):
    from app.ai.providers import parse_chain
    from app.config_dinamica import valores_no_banco

    enviados = {
        "gemini_analyze_models": gemini_analyze_models,
        "center_lat": center_lat,
        "center_lon": center_lon,
    }
    # campo ausente no POST e "sem mudanca", nunca "apague": um formulario
    # parcial nao pode zerar o que o dono salvou noutra tela
    enviados = {campo: bruto.strip() for campo, bruto in enviados.items()
                if bruto is not None}
    # A caixa da cadeia aceita um modelo por linha; grava no formato de
    # sempre, separado por virgula e sem espacos.
    for campo in ("gemini_analyze_models",):
        if campo in enviados:
            enviados[campo] = _cadeia_normalizada(enviados[campo])
    # campo que o dono nao tocou nao e gravado nem validado: uma pagina
    # desatualizada nao regrava valor velho, e um campo torto de outra secao
    # nao trava o Salvar desta
    enviados = {
        campo: valor for campo, valor in enviados.items()
        if not _intocado(form, campo, valor,
                         _cadeia_normalizada if campo.endswith("_models")
                         else (lambda v: v.strip()))}
    try:
        for campo in ("gemini_analyze_models",):
            if enviados.get(campo):
                parse_chain(enviados[campo])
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
    for campo, bruto, limpar in (("gemini_api_key", gemini_api_key,
                                  limpar_gemini_api_key),):
        if limpar:
            enviados[campo] = ""
        elif (bruto or "").strip() and not _intocado(form, campo, bruto.strip()):
            enviados[campo] = bruto.strip()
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
            return _redirect("/system", "Nada mudou na configuracao de IA: "
                                        "nenhum campo desta secao foi alterado.")
        set_settings(s, valores)
    salvos = [ROTULOS_IA[campo] + (" (apagada)" if not valores[campo] else "")
              for campo in ROTULOS_IA if campo in valores]
    return _redirect("/system", f"Salvo na IA: {_lista_do_que_salvou(salvos)}.")


def _cadeia_normalizada(texto: str) -> str:
    """Cadeia como o banco guarda: `a:1:2,b:3:4`, sem espacos nem linhas."""
    return ",".join(parte.strip() for parte in re.split(r"[,\n]", texto)
                    if parte.strip())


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
    chain = pool.chain_analyze
    if not chain:
        return _redirect(
            "/system", "Configure a chave do Gemini antes de testar.")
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


# ------------------------------------------------------- saude dos perfis
#
# A aba Perfis saiu em 24/11/2026: criar, mudar ou remover um perfil agora e
# trabalho de codigo, com teste (um arquivo em app/products/, como iphone.py).
# No banco de producao a sobreposicao nunca foi usada. O que a aba tinha de
# util, a saude de cada perfil, mora agora na aba Status.


def _perfis_com_saude(s) -> list[dict]:
    """Uma linha por perfil efetivo, na ordem do `<select>` de busca.

    Perfil sem busca e sem anuncio nenhum (ex.: iPad hoje) aparece igual,
    zerado: some da lista so quando sai do codigo.
    """
    saude = overrides.saude(s)
    erros = overrides.erros()
    buscas_ativas = dict(s.execute(
        select(Search.profile_key, func.count(Search.id))
        .where(Search.active.is_(True), Search.archived.is_(False))
        .group_by(Search.profile_key)
    ).all())
    linhas = []
    for perfil in all_profiles():
        item = saude.get(perfil.key, {})
        linhas.append({
            "key": perfil.key,
            "nome": perfil.display_name,
            "buscas": buscas_ativas.get(perfil.key, 0),
            "coletados": item.get("coletados", 0),
            "analisados": item.get("analisados", 0),
            "com_chave": item.get("com_chave", 0),
            "com_referencia": item.get("com_referencia", 0),
            "sem_palavra": item.get("sem_palavra", 0),
            "repontuando": item.get("repontuando", 0),
            "mudo": item.get("mudo", False),
            "erros": erros.get(perfil.key, []),
        })
    return linhas
