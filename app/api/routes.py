"""Tela de Buscas, com os topicos do Telegram. As outras telas ficam em
`rotas_*.py`."""
from __future__ import annotations

import json
import logging
from datetime import timedelta, timezone

from fastapi import APIRouter, Form, HTTPException, Request
from fastapi.responses import RedirectResponse
from sqlalchemy import func, select, update

from app import busca_local, limites
from app.apagar_busca import apagar_busca, ids_da_familia
from app.api.comum import _redirect, _responder, _sf, quer_json, templates
from app.api.glossario import DICAS, ha
from app.config_dinamica import config_efetiva
from app.db import MADRID, devolver_paginas, utcnow
from app.models import Notification, Search
from app.preferencias import CONJUNTOS
from app.products import all_profiles, get_profile
from app.settings_store import get_setting, set_setting
from app.telegram import _topico_de_setting, resolve_route
from app.telegram_topicos import (INEXISTENTE, REABERTO, chat_e_forum,
                                  criar_topico, fechar_topico, reabrir_topico)
from app.wallapop.client import WallapopClient, WallapopError
from app.wallapop.urlmap import centro, params_for_sweep, search_url_to_params

router = APIRouter()
log = logging.getLogger(__name__)


@router.get("/")
def root():
    return RedirectResponse("/searches", status_code=303)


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


JANELA_ALERTAS = timedelta(days=7)


def alertas_7_dias(session) -> dict[int, int]:
    """Alertas ENVIADOS nos ultimos 7 dias, por busca (uma consulta agrupada).

    So `status == "sent"` conta: pendente, calado e envio incerto nao sao
    "alerta que chegou". Busca sem alerta nao aparece no dict (use `.get(id, 0)`).
    """
    desde = utcnow() - JANELA_ALERTAS
    linhas = session.execute(
        select(Notification.search_id, func.count())
        .where(Notification.status == "sent",
               Notification.sent_at >= desde,
               Notification.search_id.is_not(None))
        .group_by(Notification.search_id)).all()
    return {busca: n for busca, n in linhas}


def _madri(quando):
    """Data naive em UTC (como o banco guarda) na hora de Madri."""
    return quando.replace(tzinfo=timezone.utc).astimezone(MADRID)


def _data_de_madri(quando) -> str:
    return _madri(quando).strftime("%d/%m %H:%M")


def _hora_de_madri(quando, agora=None) -> str:
    """'15:30' (hoje) ou '11/12 15:30', na hora de Madri."""
    local = _madri(quando)
    hoje = _madri(agora or utcnow())
    return local.strftime("%H:%M" if local.date() == hoje.date()
                          else "%d/%m %H:%M")


def _resumo_da_busca(search: Search) -> str:
    return (f"até {search.teto_eur} €" if search.teto_eur is not None
            else f"nota ≥ {search.min_score}")


def dados_da_busca(session, search: Search, alertas: int = 0) -> dict:
    """O que a linha de uma busca mostra, em tipos que viram JSON.

    E a FONTE UNICA da linha: a pagina renderiza daqui e o JS aplica o mesmo
    dict quando o servidor responde a um salvamento ou a uma pausa.
    `estado`: pausada | bloqueada | baseline | sensor | ativa (nessa ordem de
    prioridade). `ponto` e a classe do quadradinho; `texto` so existe quando o
    estado nao e o normal (o normal e dito so para leitor de tela).
    """
    agora = utcnow()
    dica = ""
    if not search.active:
        estado, ponto, texto = "pausada", "desconhecido", "pausada"
    elif limites.busca_bloqueada(search, agora):
        estado, ponto = "bloqueada", "atencao"
        texto = f"bloqueada até {_hora_de_madri(search.blocked_until, agora)}"
    elif not search.baseline_done:
        estado, ponto, texto, dica = ("baseline", "atencao",
                                      "baseline em andamento", "baseline")
    elif not search.notify_enabled:
        estado, ponto, texto, dica = "sensor", "sensor", "sensor", "sensor"
    else:
        estado, ponto, texto = "ativa", "ok", ""
    quando = search.last_incremental_at
    topico = search.telegram_topic_id
    return {
        "id": search.id, "nome": search.name, "estado": estado,
        "ponto": ponto, "texto": texto,
        "cls": {"atencao": "atencao", "sensor": "sensor"}.get(ponto, ""),
        "dica": DICAS[dica] if dica else "",
        "sr": "alertando" if estado == "ativa" else "",
        "resumo": _resumo_da_busca(search),
        "alertas": alertas,
        "alertas_texto": f"{alertas} {'alerta' if alertas == 1 else 'alertas'}"
                         " · 7 dias",
        "quando": ha(quando),
        "quando_titulo": _data_de_madri(quando) if quando else "",
        "pausada": not search.active,
        "topico": "" if topico is None else str(topico),
        "fecha_topico": _topico_a_fechar(session, search) is not None,
    }


@router.get("/searches")
def searches_page(request: Request, msg: str = ""):
    with _sf(request)() as s:
        searches = s.execute(select(Search).where(Search.archived.is_(False))
                             .order_by(Search.created_at)).scalars().all()
        arquivadas = s.execute(select(Search).where(Search.archived.is_(True))
                               .order_by(Search.name)).scalars().all()
        alertas = alertas_7_dias(s)
        linhas = [{"s": x, "d": dados_da_busca(s, x, alertas.get(x.id, 0))}
                  for x in searches]
    # quem ja tem local viva (nao arquivada) nao ganha o botao de novo
    com_local = {x.origem_id for x in searches if x.origem_id is not None}
    raios = {x.id: busca_local.raio_de(x.api_params)
             for x in searches if x.origem_id is not None}
    return templates.TemplateResponse(
        request=request, name="searches.html",
        context={"msg": msg, "linhas": linhas, "arquivadas": arquivadas,
                 "perfis": all_profiles(),
                 "com_local": com_local, "raios": raios,
                 "raio_padrao": busca_local.RAIO_PADRAO_KM,
                 "intervalo_local": busca_local.INTERVALO_PADRAO_MIN})


def _busca_json(request: Request, search_id: int) -> dict | None:
    """O resumo da linha de uma busca, lido agora (depois de gravar)."""
    with _sf(request)() as s:
        search = s.get(Search, search_id)
        if search is None:
            return None
        return dados_da_busca(s, search,
                              alertas_7_dias(s).get(search_id, 0))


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
                  sensor: bool = Form(False), notify_backlog: bool = Form(False),
                  criar_local: bool = Form(False),
                  raio_km: str = Form(str(busca_local.RAIO_PADRAO_KM))):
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
    # O raio da local confere ANTES de gravar: busca principal criada e local
    # recusada por um raio torto seria uma falha evitavel.
    if criar_local and busca_local.raio_valido(raio_km) is None:
        return _redirect("/searches", f"Raio invalido: {raio_km} (km)")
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
    recado = (f"Busca criada, {len(items)} anuncios na primeira pagina. "
              f"Baseline comeca no proximo ciclo.")
    if criar_local:
        # Mesma logica do botao "Criar versao local"; se a local falhar, a
        # principal continua criada e a mensagem diz o que faltou.
        ok, msg_local = _criar_local(
            request, search_id, f"{name.strip()} · Cáceres", raio_km,
            teto_eur, busca_local.INTERVALO_PADRAO_MIN)
        recado += (" " + msg_local if ok else
                   f" A versao local nao foi criada: {msg_local}")
    return _redirect("/searches", recado)


@router.post("/searches/{search_id}/local")
def create_local_search(
        request: Request, search_id: int, name: str = Form(...),
        raio_km: str = Form(str(busca_local.RAIO_PADRAO_KM)),
        teto_eur: str = Form(""),
        interval_minutes: int = Form(busca_local.INTERVALO_PADRAO_MIN)):
    """Cria a irma local de uma busca: mesmo produto, preso ao raio de casa.

    E um retrato: editar a origem depois nao muda a local.
    """
    _ok, msg = _criar_local(request, search_id, name, raio_km, teto_eur,
                            interval_minutes)
    return _redirect("/searches", msg)


def _criar_local(request: Request, search_id: int, name: str, raio_km: str,
                 teto_eur: str, interval_minutes: int) -> tuple[bool, str]:
    """O miolo de "criar versao local": (deu certo?, mensagem).

    Compartilhado pelo botao da busca e pela caixa "Criar tambem a versao
    local" da Nova busca. Nao responde HTTP: quem chama decide o redirect.
    """
    raio = busca_local.raio_valido(raio_km)
    if raio is None:
        return False, f"Raio invalido: {raio_km} (km)"
    try:
        teto = _teto_do_form(teto_eur)
    except ValueError:
        return False, f"Teto invalido: {teto_eur}"
    with _sf(request)() as s:
        origem = s.get(Search, search_id)
        recusa = _recusa_da_local(s, origem)
        if recusa:
            return False, recusa
        lat, lon = centro(config_efetiva(s, request.app.state.cfg))
        try:
            params = busca_local.params_locais(
                json.loads(origem.api_params), raio, lat, lon)
        except (ValueError, TypeError, AttributeError):
            return False, "Os parametros da busca de origem estao ilegiveis."
    try:
        items, _token = _client(request).search_page(
            params_for_sweep(params, incremental=True))
    except (ValueError, WallapopError) as exc:
        return False, f"Erro: {exc}"
    with _sf(request)() as s:
        origem = s.get(Search, search_id)
        # de novo: um duplo clique passa pela guarda antes de a primeira gravar
        recusa = _recusa_da_local(s, origem)
        if recusa:
            return False, recusa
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
    return True, (f"Busca local criada ({raio} km), {len(items)} anuncios "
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
            return _responder(request, "/searches", "Busca nao encontrada.",
                              ok=False, status=404)
        search.active = not search.active
        s.commit()
        state = "retomada" if search.active else "pausada"
    return _responder(request, "/searches", f"Busca {state}.",
                      busca=_busca_json(request, search_id)
                      if quer_json(request) else None)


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


@router.post("/searches/{search_id}/restaurar")
def restaurar_search(request: Request, search_id: int):
    """Traz uma busca arquivada de volta, PAUSADA (nada alerta sem o dono ver).

    Tenta reabrir o topico proprio dela no Telegram. Rede fora: restaura mesmo
    assim e avisa. Topico que o Telegram diz nao existir (foi apagado):
    `telegram_topic_id = None`, e retomar a busca cria um novo.
    """
    topico = chat = token = None
    with _sf(request)() as s:
        search = s.get(Search, search_id)
        if search is None or not search.archived:
            return _redirect("/searches", "Busca arquivada nao encontrada.")
        # Mesma regra de `_recusa_da_local`: a familia avisa um anuncio uma vez
        # so, e isso pressupoe uma origem viva e no maximo uma local viva.
        if search.origem_id is not None:
            origem = s.get(Search, search.origem_id)
            if origem is None or origem.archived:
                return _redirect(
                    "/searches",
                    f"Nao deu para restaurar \"{search.name}\": a busca de "
                    "origem esta arquivada. Restaure a origem primeiro.")
            outra = s.execute(select(Search.id).where(
                Search.origem_id == search.origem_id,
                Search.archived.is_(False),
                Search.id != search.id)).scalars().first()
            if outra is not None:
                return _redirect(
                    "/searches",
                    f"Nao deu para restaurar \"{search.name}\": a origem ja "
                    "tem outra versao local.")
        search.archived = False
        search.active = False
        nome = search.name
        if search.telegram_topic_id:
            topico = search.telegram_topic_id
            token = get_setting(s, "telegram_token")
            chat, _ = resolve_route(s, search)
        s.commit()
    recado = f"Busca \"{nome}\" restaurada, pausada."
    if topico and token and chat:
        # Depois do commit e fora da sessao: rede nunca dentro de transacao.
        try:
            resultado = reabrir_topico(token, str(chat), int(topico))
        except Exception:
            log.exception("Falha ao reabrir o topico %s", topico)
            resultado = None
        if resultado == REABERTO:
            recado += " Topico reaberto."
        elif resultado == INEXISTENTE:
            with _sf(request)() as s:
                busca = s.get(Search, search_id)
                # so zera se ninguem mexeu no topico enquanto a rede respondia
                if busca is not None and busca.telegram_topic_id == topico:
                    busca.telegram_topic_id = None
                    s.commit()
            # Fora da sessao (rede). So cria porque o tipo "inexistente" foi
            # confirmado agora; o toggle nunca cria topico por conta propria.
            try:
                novo = _abrir_topico_da_busca(_sf(request), search_id)
            except Exception:
                log.exception("Falha ao recriar o topico da busca %s",
                              search_id)
                novo = None
            recado += (" O topico tinha sido apagado no Telegram; um novo "
                       "foi criado." if novo else
                       " O topico tinha sido apagado no Telegram; crie um "
                       "novo em Avancado > Criar topico.")
        else:
            recado += (" Nao deu para reabrir o topico no Telegram (veja o "
                       "log); a busca voltou assim mesmo.")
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
    def recusa(msg: str, status: int | None = None):
        return _responder(request, "/searches", msg, ok=False, status=status)

    # O JS salva a cada mudanca de campo e mostra o valor que o dono digitou:
    # arredondar em silencio (como o formulario sem JS faz) deixaria a tela
    # dizendo uma coisa e o banco guardando outra. Entao, em JSON, o que esta
    # fora da faixa e RECUSADO com o motivo; sem JSON nada muda.
    if quer_json(request):
        erro = _erro_estrito(name, min_score, interval_minutes,
                             price_drop_pct, teto_eur, margem_pct)
        if erro:
            return recusa(erro)
    if not _profile_key_valida(profile_key):
        return recusa(f"Tipo de produto desconhecido: {profile_key}")
    if regras and regras not in CONJUNTOS:
        return recusa(f"Conjunto de regras desconhecido: {regras}")
    if margem_pct is not None and not 0 <= margem_pct <= 100:
        return recusa(f"Margem invalida: {margem_pct} (use 0 a 100)")
    try:
        teto = _teto_do_form(teto_eur) if teto_eur is not None else None
    except ValueError:
        return recusa(f"Teto invalido: {teto_eur}")
    raio = None
    if raio_km is not None:
        raio = busca_local.raio_valido(raio_km)
        if raio is None:
            return recusa(f"Raio invalido: {raio_km} (km)")
    with _sf(request)() as s:
        search = s.get(Search, search_id)
        if search is None:
            return recusa("Busca nao encontrada.", status=404)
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
    return _responder(request, "/searches", recado,
                      busca=_busca_json(request, search_id)
                      if quer_json(request) else None)


def _erro_estrito(name: str, min_score: int, interval_minutes: int,
                  price_drop_pct: int, teto_eur: str | None,
                  margem_pct: int | None) -> str | None:
    """O primeiro campo fora da faixa, em frase curta (so no modo JSON)."""
    if not name.strip():
        return "o nome não pode ficar vazio"
    if teto_eur is not None:
        try:
            if (_teto_bruto(teto_eur) or 0) < 0:
                return "o teto não pode ser negativo"
        except ValueError:
            pass  # o "Teto invalido" de sempre cobre o ilegivel
    if not 0 <= min_score <= 100:
        return "a nota vai de 0 a 100"
    if margem_pct is not None and not 0 <= margem_pct <= 100:
        return "a margem vai de 0 a 100"
    if interval_minutes < 1:
        return "o intervalo mínimo é 1 minuto"
    if interval_minutes > 525_600:
        return "o intervalo máximo é 525600 minutos (1 ano)"
    if price_drop_pct < 1:
        return "a queda mínima é 1%"
    return None


def _teto_bruto(valor: str) -> int | None:
    """Como `_teto_do_form`, mas SEM o piso em zero (para enxergar o negativo)."""
    v = (valor or "").strip().replace(",", ".")
    return int(float(v)) if v else None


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
