"""Agendador central. Uma thread, ciclos curtos, nenhuma excecao mata o loop."""
from __future__ import annotations

import faulthandler
import logging
import os
import sys
import sqlite3
import threading
import time
from contextlib import contextmanager
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4

from sqlalchemy import func, select

from app import fotos, limites, retencao
from app.ai.analyze import process_pending, repontuar_pendentes
from app.config import Config
from app.config_dinamica import assinatura_de_config, config_efetiva
from app.db import now_madrid, today_madrid, utcnow
from app.fila_vendedores import (
    SELLER_BACKFILL_INTERVAL_SECONDS,
    backfill_um_vendedor,
    processar_fila_vendedores,
    segundos_ate_proximo_vendedor,
)
from app.models import Analysis, Search
from app.products import overrides
from app.settings_store import get_setting, set_setting
from app.sweeps import (
    SearchConfigError,
    run_baseline,
    run_full_sweep,
    run_incremental,
)
from app.telegram import notify_ops
from app.vendedores import SellerQuotaExhausted
from app.wallapop.client import WallapopBlocked, WallapopError, WallapopSchemaError

log = logging.getLogger(__name__)

# Uma busca recebe uma pagina por vez. O cursor persistido guarda o restante
# para o proximo ciclo, permitindo que todas as buscas tenham a sua vez antes
# de uma consulta larga continuar descendo no catalogo.
PAGINAS_POR_TURNO = 1
# Incremental: o topo (o alerta) mais uma pagina de continuacao, se sobrar teto
# alem da reserva. A continuacao so disputa a sobra; o topo sai sempre.
PAGINAS_POR_TURNO_INCREMENTAL = 2

# Etapa do ciclo que passa disto vai para o log (INFO). A partir da metade do
# limite do watchdog vira WARNING: e o aviso antes de ele matar o processo.
# Conta so o TRABALHO: a pausa anti-ban da fila (2-4 s por requisicao) e o
# ritmo combinado, nao lentidao, e sozinha levava as varreduras a 30-50 s.
ETAPA_LENTA_S = 30.0
ETAPA_MUITO_LENTA_S = 300.0


def incremental_due(search: Search, now: datetime) -> bool:
    """A busca esta vencida? Com ruido de +-20% por busca e por ciclo.

    Sem o ruido, buscas com o mesmo intervalo vencem no mesmo segundo para
    sempre e o bot bate em rajada, que e o padrao mais facil de reconhecer do
    lado de la. O ruido e DETERMINISTICO (semente por busca, dia e hora), entao
    ele desalinha sem tornar o agendamento imprevisivel para quem depura.
    """
    if not search.baseline_done:
        return False
    if search.last_incremental_at is None:
        return True
    ruido = limites.ruido_do_intervalo(search.id, now)
    return now >= search.last_incremental_at + timedelta(
        minutes=search.interval_minutes * (1 + ruido))


# Hora (Madri) a partir da qual sai o backup do dia: de madrugada, antes da
# faxina e fora do pico das varreduras completas.
BACKUP_HORA = 4
# As completas se espalham por esta janela, em horas, ate `full_sweep_hour`.
HORAS_DE_ESCALONAMENTO = 6


def full_sweep_due(search: Search, madrid_now: datetime, hour: int) -> bool:
    """Uma volta completa por dia, contada pelo FIM da anterior.

    Pelo fim, e nao pelo inicio (`last_full_sweep_at`, que e prova de cobertura
    e nao agenda): com a retomada parcial, uma varredura comeca as 23h40 e
    termina as 00h20, e agendar pelo inicio daria a volta por vencida no mesmo
    dia em que ela acabou de terminar.

    `hour` e a ULTIMA hora de inicio: cada busca sai entre `hour - 5` e `hour`,
    conforme o id, para as completas nao vencerem todas juntas. Para tras (e
    nao para a frente) porque assim `hour=0` segue valendo para todas.
    """
    hora = max(0, hour - (search.id or 0) % HORAS_DE_ESCALONAMENTO)
    if not search.baseline_done or madrid_now.hour < hora:
        return False
    if search.full_sweep_done_at is None:
        return True
    last_madrid = search.full_sweep_done_at.replace(
        tzinfo=timezone.utc).astimezone(madrid_now.tzinfo)
    return last_madrid.date() < madrid_now.date()


def run_backup(db_path: str, backup_dir: str, keep: int = 7) -> Path:
    directory = Path(backup_dir)
    directory.mkdir(parents=True, exist_ok=True)
    dest = directory / f"wallapop-{today_madrid()}.db"
    temporary = directory / f".wallapop-{uuid4().hex}.tmp"
    try:
        conn = sqlite3.connect(db_path)
        try:
            conn.execute("VACUUM INTO ?", (str(temporary),))
        finally:
            conn.close()

        with sqlite3.connect(temporary) as backup:
            result = backup.execute("PRAGMA quick_check").fetchone()
        if result != ("ok",):
            raise RuntimeError(f"Backup SQLite invalido: {temporary}")

        # O temporario fica no mesmo diretorio para a troca ser atomica no
        # mesmo filesystem. Ate este ponto, o backup anterior segue intacto.
        os.replace(temporary, dest)

        backups = sorted(directory.glob("wallapop-*.db"))
        for old in backups[:-keep]:
            old.unlink()
        return dest
    except Exception:
        temporary.unlink(missing_ok=True)
        raise


class _ClienteContado:
    """O cliente do ciclo, com o medidor do orcamento em volta.

    Duas contas saem daqui, e as duas sao GLOBAIS (do ciclo, nao da busca): o
    que ja se gastou do teto anti-ban e quantos itens a API devolveu. Medir no
    limite do cliente e o que faz a segunda conta significar "o feed", e nao "o
    que era novo": um feed que emudece devolve zero itens, inclusive conhecidos,
    enquanto uma varredura sem novidade devolve os de sempre.

    O debito e por REQUISICAO, gravado antes de a requisicao sair. Fechar a
    conta so no fim do ciclo perdia tudo quando o watchdog derrubava o processo
    (`os._exit(1)`), e um processo em ciclo de morte voltaria a cada restart
    lendo gasto zerado e regastando o teto inteiro: o freio ficaria MENOS
    conservador exatamente na hora em que ele precisa apertar.
    """

    def __init__(self, alvo, sf):
        self._alvo = alvo
        self._sf = sf
        self.paginas = 0
        self.detalhes = 0
        self.vendedores = 0
        self.itens = 0
        self._paginas_do_ciclo: dict[tuple, tuple[list, str | None]] = {}

    def _debita(self, paginas: int = 0, detalhes: int = 0,
                vendedores: int = 0) -> None:
        with self._sf() as s:
            limites.registrar_consumo(s, paginas=paginas, detalhes=detalhes,
                                      vendedores=vendedores)
            s.commit()

    def search_page(self, params, next_page=None):
        chave = (tuple(sorted(params.items())), next_page)
        if chave in self._paginas_do_ciclo:
            items, token = self._paginas_do_ciclo[chave]
            # `itens` mede o que cada busca enxergou, inclusive quando a leitura
            # veio da coleta compartilhada. `paginas` mede chamadas externas.
            self.itens += len(items)
            return items, token
        # Conta ANTES de chamar: a requisicao que levantou excecao bateu no
        # Wallapop do mesmo jeito e gasta o teto igual.
        self.paginas += 1
        self._debita(paginas=1)
        items, token = self._alvo.search_page(params, next_page)
        self._paginas_do_ciclo[chave] = (items, token)
        self.itens += len(items)
        return items, token

    def item_detail(self, item_id: str):
        self.detalhes += 1
        self._debita(detalhes=1)
        return self._alvo.item_detail(item_id)

    # As duas consultas de vendedor debitam o BALDE PROPRIO (`vendedores`), e
    # nao o do detalhe: ver a razao escrita em `limites.resta_vendedores`.
    def _debita_vendedor_se_couber(self) -> bool:
        """Reserva uma chamada sem deixar perfil + stats ultrapassar o teto."""
        with self._sf() as s:
            if limites.resta_vendedores(s) <= 0:
                return False
            limites.registrar_consumo(s, vendedores=1)
            s.commit()
        self.vendedores += 1
        return True

    def user_profile(self, user_id: str):
        if not self._debita_vendedor_se_couber():
            raise SellerQuotaExhausted("teto diario de vendedores esgotado")
        return self._alvo.user_profile(user_id)

    def user_stats(self, user_id: str):
        if not self._debita_vendedor_se_couber():
            raise SellerQuotaExhausted("teto diario de vendedores esgotado")
        return self._alvo.user_stats(user_id)


def _pool_padrao(cfg: Config, sf):
    """Fabrica do pool de IA (import tardio para nao circular com providers)."""
    from app.ai.providers import ProviderPool

    return ProviderPool(cfg, sf)


class Worker(threading.Thread):
    """O laco do Wallapop: varreduras, vendedores, avisos e manutencao.

    Com `ia_separada=True` (producao, onda 9) a fila de IA e a repontuacao
    saem daqui e vao para `LacoIA`, numa thread propria: uma chamada de IA
    presa (Gemini com 503, ate 90 s por modelo) deixava TODAS as varreduras
    paradas, e uma varredura longa deixava a fila de IA parada. Todo o trafego
    com o Wallapop continua nesta thread, entao o teto anti-ban, o freio e o
    `RequestGate` seguem com um dono so.

    `loop_once()` continua sendo a volta inteira, IA incluida: e o que os
    testes e os scripts chamam.
    """

    def __init__(self, sf, cfg: Config, client, pool, stop_event=None,
                 clock=time.monotonic, pool_factory=None, gate=None,
                 ia_separada: bool = False):
        super().__init__(daemon=True, name="worker")
        self.ia_separada = ia_separada
        # A varredura avisa o laco de IA que pode haver analise nova, em vez
        # de ele descobrir so na proxima espera de 5 s.
        self.acordar_ia = threading.Event()
        # Marcado depois da primeira leitura da config do banco. O laco de IA
        # espera por ele: sem isto, a primeira volta dele usaria a config do
        # `.env`, e em producao quem vale e o banco (lote, teto, cortes).
        self.config_pronta = threading.Event()
        self._sf = sf
        self._cfg = cfg
        # o que vale no ciclo: o `.env` com o que o painel gravou por cima.
        # Comeca igual ao `cfg` e e recalculado no inicio de cada loop.
        self.cfg_efetiva = cfg
        self._client = client
        self._pool = pool
        # trocado pela thread do worker e lido pelas rotas e pelo poller do
        # Telegram, entao a troca passa por lock (uma atribuicao so, sem
        # janela em que alguem leia um pool pela metade)
        self._pool_lock = threading.Lock()
        self._pool_factory = pool_factory or _pool_padrao
        # assinatura do `Config` com que o pool que chegou foi montado: evita
        # reconstruir a toa e ainda pega, ja no primeiro ciclo, uma chave que
        # so existe no banco
        self._assinatura = assinatura_de_config(getattr(pool, "cfg", cfg))
        self._clock = clock
        self._http_fotos = None
        # A fila unica do processo, so para descontar as pausas dela do log de
        # etapa lenta. Sem ela (testes, scripts) nada e descontado.
        self._gate = gate
        self.stop_event = stop_event or threading.Event()
        # Desde quando TODAS as buscas ativas estao bloqueadas (relogio
        # monotonico). O bloqueio de uma busca so e rotina; o de todas e o sinal
        # de que quem esta barrado e o IP, e so esse acorda o dono.
        self._bloqueio_geral_desde: float | None = None
        self._bloqueio_notificado = False
        # Varreduras incrementais seguidas SEM NENHUM ITEM, por busca. Em
        # memoria de proposito: um restart rearma o detector, e um detector
        # rearmado erra para o lado de nao gritar.
        self._incrementais_vazias: dict[int, int] = {}
        self._feed_mudo_notificado = False
        self._teto_notificado = False
        self._sem_canal_logado: set[tuple[str, str, int]] = set()
        self._sweep_offset = 0
        self._ultimo_backfill_vendedor: float | None = None
        self.last_loop_at: datetime | None = None

    @property
    def pool(self):
        """O pool de IA que vale agora.

        Quem guardou o pool do startup numa variavel ficou com a cadeia velha
        depois da primeira troca de chave pelo painel (a tabela de cotas do
        /system e o status do Telegram mostravam modelos que ninguem mais usa).
        Rota e poller leem por aqui, sempre.
        """
        with self._pool_lock:
            return self._pool

    def run(self) -> None:
        while True:
            try:
                seller_due = segundos_ate_proximo_vendedor(self._sf)
            except Exception:
                log.exception("erro ao ler agenda de vendedores; tentando no proximo ciclo")
                seller_due = None
            delay = 5.0 if seller_due is None else max(0.1, min(5.0, seller_due))
            if self.stop_event.wait(delay):
                return
            try:
                self.volta()
            except Exception:
                log.exception("erro inesperado no loop do worker")

    def volta(self) -> None:
        """Uma volta do laco desta thread: sem a IA quando ela tem laco proprio."""
        self.loop_once(ia=not self.ia_separada)

    def volta_de_ia(self, heartbeat) -> None:
        """Uma volta do laco de IA: fila, repontuacao e aviso de backlog.

        `self.cfg_efetiva` e `self.pool` sao relidos a cada passo, e quem os
        atualiza e o laco do Wallapop (`_sync_config`): uma troca de chave no
        painel chega aqui na volta seguinte, sem segundo leitor de config.
        """
        with self._etapa("fila de IA"):
            process_pending(self._sf, self.pool, self.cfg_efetiva,
                            limit=self.cfg_efetiva.ai_budget_per_cycle,
                            heartbeat=heartbeat)
        heartbeat()
        with self._etapa("repontuacao"):
            self._repontuar(heartbeat)
        heartbeat()
        self._check_backlog()

    def _heartbeat(self) -> None:
        self.last_loop_at = utcnow()

    def _sync_config(self) -> None:
        """Le a config do banco e reconstroi o pool de IA se as chaves mudaram.

        Reconstruir o pool a cada ciclo apagaria o intervalo entre chamadas e o
        recuo de quinze minutos que ele guarda em memoria, e o bot voltaria a
        bater num provedor que acabou de recusar. Por isso a reconstrucao so
        acontece quando a assinatura muda.
        """
        try:
            with self._sf() as s:
                self.cfg_efetiva = config_efetiva(s, self._cfg)
            # a assinatura sai da config ja resolvida, sem uma segunda consulta
            assinatura = assinatura_de_config(self.cfg_efetiva)
        except Exception:
            # Sem leitura do banco o ciclo segue com o que ja tinha: config
            # velha trabalhando e melhor que ciclo perdido.
            log.exception("nao consegui ler a configuracao do banco")
            return
        if assinatura == self._assinatura:
            return
        try:
            novo = self._pool_factory(self.cfg_efetiva, self._sf)
        except Exception:
            # Cadeia de modelos torta salva na mao no banco nao pode parar
            # varredura e fila junto. Carimba a assinatura para nao repetir a
            # tentativa a cada ciclo.
            log.exception("configuracao de IA invalida no banco, "
                          "seguindo com a anterior")
            self._assinatura = assinatura
            return
        with self._pool_lock:
            self._pool = novo
        self._assinatura = assinatura
        log.info("chaves de IA mudaram no painel, pool de IA reconstruido")

    @contextmanager
    def _etapa(self, nome: str):
        """Mede a etapa do ciclo e registra no log so quando ela demora.

        Sem isto, o travamento de 11/2026 deixava o log mudo por 10 minutos
        antes de cada morte, sem dizer qual etapa segurava o ciclo.
        """
        inicio = self._clock()
        fila_antes = self._espera_na_fila()
        try:
            yield
        finally:
            duracao = self._clock() - inicio
            pausa = self._espera_na_fila() - fila_antes
            trabalho = duracao - pausa
            if trabalho >= ETAPA_LENTA_S:
                nivel = (logging.WARNING if trabalho >= ETAPA_MUITO_LENTA_S
                         else logging.INFO)
                log.log(nivel, "etapa lenta do ciclo: %s levou %.1f s "
                        "(%.1f s de pausa da fila)", nome, duracao, pausa)

    def _espera_na_fila(self) -> float:
        return self._gate.espera_acumulada() if self._gate is not None else 0.0

    def loop_once(self, ia: bool = True) -> None:
        """A volta inteira. `ia=False` e a volta do laco do Wallapop quando a
        IA tem laco proprio (`LacoIA`)."""
        self._heartbeat()
        self._sync_config()
        # mesmo com a leitura falhando: a IA segue com a config anterior,
        # como o proprio worker
        self.config_pronta.set()
        self._sync_profiles()
        with self._sf() as s:
            limites.relaxar_freio(s)
            s.commit()
        if ia:
            with self._etapa("fila de IA"):
                process_pending(self._sf, self.pool, self.cfg_efetiva,
                                limit=self.cfg_efetiva.ai_budget_per_cycle,
                                heartbeat=self._heartbeat)
            self._heartbeat()
        # Perfil e stats debitam pelo MESMO cliente contado; a consulta pode
        # precisar de duas chamadas e a segunda ainda precisa caber na cota.
        contado = _ClienteContado(self._client, self._sf)
        with self._etapa("vendedores"):
            try:
                processar_fila_vendedores(self._sf, contado)
                self._heartbeat()
                agora = self._clock()
                if (self._ultimo_backfill_vendedor is None
                        or agora - self._ultimo_backfill_vendedor >= SELLER_BACKFILL_INTERVAL_SECONDS):
                    self._ultimo_backfill_vendedor = agora
                    backfill_um_vendedor(self._sf, contado)
            except WallapopBlocked as exc:
                self._bloquear(None, exc, False)
                self._heartbeat()
                return
        with self._etapa("varreduras"):
            self._run_sweeps()
        # O que a varredura enfileirou vai para a IA ja, sem esperar a pausa
        # de 5 s do laco dela.
        self.acordar_ia.set()
        self._avisar_uso_das_coletas()
        self._heartbeat()
        if ia:
            with self._etapa("repontuacao"):
                self._repontuar()
            self._heartbeat()
            self._check_backlog()
        with self._etapa("manutencao"):
            self._maybe_backup()
            # a copia do banco e o passo mais longo da manutencao: bate antes
            # de comecar a faxina para as duas nao somarem no watchdog
            self._heartbeat()
            self._faxina_de_espaco()
            self._fotos()
        self._heartbeat()

    def _sync_profiles(self) -> None:
        """Recarrega o registro efetivo de perfis se o carimbo mudou (T1.21).

        `overrides.talvez_recarregar` ja se limita sozinho a checar o banco a
        cada `CHECAGEM_SEGUNDOS` (10s): chamar isto em TODO ciclo de 5s do
        worker nao custa uma consulta extra na maioria das voltas, e e o que
        faz um override ou perfil criado pelo painel alcancar a analise em
        andamento sem esperar o proximo deploy.
        """
        try:
            with self._sf() as s:
                overrides.talvez_recarregar(s)
        except Exception:
            # Perfil torto no banco nao pode travar a varredura nem a fila de
            # IA: o registro segue com o que ja tinha (o codigo, na pior
            # das hipoteses) ate a proxima checagem.
            log.exception("nao consegui recarregar perfis do painel")

    def _run_sweeps(self) -> None:
        with self._sf() as s:
            searches = s.execute(select(Search).where(
                Search.active.is_(True),
                Search.archived.is_(False)).order_by(Search.id)).scalars().all()
            paginas_livres = limites.resta_paginas(s)
            detalhes_livres = limites.resta_detalhes(s)
        if not searches:
            return
        desloc = self._sweep_offset % len(searches)
        searches = searches[desloc:] + searches[:desloc]
        self._sweep_offset = (desloc + 1) % len(searches)
        now = utcnow()
        madrid = now_madrid()
        # O conjunto de bloqueadas sai daqui, antes de qualquer saida
        # antecipada: sem ele, o caminho do teto esgotado avaliaria o bloqueio
        # geral com o conjunto vazio e engoliria (ou inverteria) o episodio.
        bloqueadas = {s.id for s in searches if limites.busca_bloqueada(s, now)}
        if paginas_livres <= 0:
            # Teto no fim para o bot INTEIRO, incrementais junto, e nenhum dos
            # tres detectores enxerga isso: o heartbeat continua batendo, o
            # watchdog fica satisfeito e o detector de feed mudo so conta
            # incremental que rodou. Sem este aviso o dono ve uma tela saudavel
            # enquanto nenhum alerta sai.
            self._avisar_teto_esgotado()
            self._avaliar_bloqueio_geral(searches, bloqueadas)
            return
        self._teto_notificado = False
        reserva = limites.reserva_para_incrementais(
            [b.interval_minutes for b in searches], now)
        # Um cliente contado por ciclo: e por ele que passa TODA requisicao das
        # varreduras, e e dai que saem as duas contas globais (o consumo do
        # orcamento e o silencio do feed). Contar dentro de cada varredura faria
        # o teto valer N vezes o numero de buscas.
        contado = _ClienteContado(self._client, self._sf)
        cortou = False
        # bloqueio vindo da consulta de vendedor no meio da volta: o Wallapop
        # reclamou, entao as varreduras restantes ficam para a proxima volta
        parar = False
        config_invalida: set[int] = set()
        try:
            for search in searches:
                if self.stop_event.is_set():
                    return
                if search.id in bloqueadas:
                    continue
                cfg_da_vez = self._cfg_da_vez(paginas_livres, detalhes_livres,
                                              contado)
                if cfg_da_vez is None:
                    break
                try:
                    if not search.baseline_done:
                        run_baseline(self._sf, contado, search.id, cfg_da_vez,
                                     heartbeat=self._heartbeat)
                        self._varredura_limpa(search.id)
                    elif incremental_due(search, now):
                        # O topo e o alerta e sai sempre; a continuacao
                        # (pagina atras do topo) disputa so a sobra do teto
                        # alem da reserva das incrementais.
                        folga = paginas_livres - contado.paginas - reserva
                        por_turno = (PAGINAS_POR_TURNO_INCREMENTAL
                                     if folga >= PAGINAS_POR_TURNO_INCREMENTAL
                                     else PAGINAS_POR_TURNO)
                        cfg_incr = self._cfg_da_vez(
                            paginas_livres, detalhes_livres, contado,
                            por_turno=por_turno)
                        if cfg_incr is None:
                            break
                        antes = contado.itens
                        run_incremental(self._sf, contado, search.id, cfg_incr,
                                        heartbeat=self._heartbeat)
                        self._registra_incremental(search.id,
                                                   contado.itens - antes)
                        # So quem VARREU limpo zera o nivel: uma busca que nem
                        # chegou a perguntar nao provou que o Wallapop a atende
                        # de novo, e perdoa-la aqui devolveria o nivel zero de
                        # graca a cada ciclo em que ela nao estivesse vencida.
                        self._varredura_limpa(search.id)
                except WallapopBlocked as exc:
                    cortou = self._bloquear(search.id, exc, cortou)
                    bloqueadas.add(search.id)
                except WallapopSchemaError as exc:
                    self._alert_once(
                        "schema_alert_date",
                        f"Wallapop mudou o formato da API, preciso de "
                        f"manutencao: {exc}")
                except WallapopError as exc:
                    log.warning("wallapop indisponivel na busca %s, tentando no "
                                "proximo ciclo: %s", search.id, exc)
                except SearchConfigError as exc:
                    config_invalida.add(search.id)
                    log.warning("configuracao invalida na busca %s; as demais "
                                "seguem normalmente: %s", search.id, exc)
                self._heartbeat()
                if self._vendedores_vencidos(contado, cortou):
                    cortou = parar = True
                    break
            for search in searches:
                if self.stop_event.is_set():
                    return
                if parar:
                    break
                if search.id in bloqueadas or not full_sweep_due(
                        search, madrid, self.cfg_efetiva.full_sweep_hour):
                    continue
                cfg_da_vez = self._cfg_da_vez(paginas_livres, detalhes_livres,
                                              contado, reserva=reserva)
                if cfg_da_vez is None:
                    break
                try:
                    run_full_sweep(self._sf, contado, search.id, cfg_da_vez,
                                   heartbeat=self._heartbeat)
                    self._varredura_limpa(search.id)
                except WallapopBlocked as exc:
                    cortou = self._bloquear(search.id, exc, cortou)
                    bloqueadas.add(search.id)
                except WallapopSchemaError as exc:
                    self._alert_once(
                        "schema_alert_date",
                        f"Wallapop mudou o formato da API, preciso de "
                        f"manutencao: {exc}")
                except WallapopError as exc:
                    log.warning("wallapop indisponivel na varredura completa da "
                                "busca %s: %s", search.id, exc)
                except SearchConfigError as exc:
                    config_invalida.add(search.id)
                    log.warning("configuracao invalida na varredura completa da "
                                "busca %s; as demais seguem normalmente: %s",
                                search.id, exc)
                self._heartbeat()
                if self._vendedores_vencidos(contado, cortou):
                    cortou = True
                    break
        finally:
            self._heartbeat()
        self._avaliar_bloqueio_geral(searches, bloqueadas)
        self._avaliar_feed_mudo(searches, bloqueadas | config_invalida)

    def _vendedores_vencidos(self, contado, ja_cortou: bool) -> bool:
        """Consulta o vendedor de alerta que venceu durante a varredura.

        Entre uma busca e outra, e nao so no inicio da volta: o alerta em
        `waiting_seller` tem prazo de 120 s, com tentativas aos 0, 20, 60 e
        90 s, e uma volta inteira de varreduras (a completa da manha) passa
        disso. Pelo mesmo cliente contado da varredura, entao o teto e o
        freio continuam com um dono so.

        Devolve True quando o Wallapop bloqueou a consulta (o bloqueio ja foi
        registrado): quem chama encerra as varreduras desta volta.
        """
        try:
            if segundos_ate_proximo_vendedor(self._sf) != 0:
                return False
            processar_fila_vendedores(self._sf, contado)
        except WallapopBlocked as exc:
            self._bloquear(None, exc, ja_cortou)
            return True
        except Exception:
            # Falha aqui custa a consulta, nunca as varreduras que faltam: o
            # inicio da proxima volta tenta de novo.
            log.exception("fila de vendedores falhou entre as buscas")
        finally:
            self._heartbeat()
        return False

    def _avisar_teto_esgotado(self) -> None:
        """Um aviso por episodio, no padrao do bloqueio: fala uma vez e cala.

        Reaberto (`_teto_notificado = False`) assim que sobra teto de novo, que
        e o que faz o proximo esgotamento voltar a falar em vez de o bot ficar
        mudo para sempre depois do primeiro.
        """
        if self._teto_notificado:
            return
        with self._sf() as s:
            estado = limites.estado_freio(s)
            notify_ops(s, f"Teto de paginas esgotado nesta janela (freio em "
                          f"{estado['fator']}%): nenhuma varredura, e portanto "
                          f"nenhum alerta, ate a janela virar.")
            s.commit()
        self._teto_notificado = True
        log.warning("teto de paginas esgotado nesta janela, nenhuma varredura")

    def _cfg_da_vez(self, paginas_livres: int, detalhes_livres: int,
                    contado, reserva: int = 0,
                    por_turno: int = PAGINAS_POR_TURNO) -> Config | None:
        """A config desta varredura, ja aparada pelo que resta do orcamento.

        A sobra e recalculada A CADA busca com o que o ciclo ja gastou: ler a
        sobra uma vez e usa-la dentro do laco faria o teto valer uma vez por
        busca, que e o vazamento classico deste tipo de contabilidade.

        `reserva` e o piso de paginas que a varredura completa nao encosta,
        para ela nao levar o balde inteiro e deixar as incrementais (que sao o
        alerta) sem nada pelo resto da hora. Com ele vale tambem a reserva de
        detalhes do dia (`limites.DETALHES_RESERVADOS_PARA_INCREMENTAIS`).
        """
        paginas = paginas_livres - contado.paginas - reserva
        if paginas <= 0:
            log.info("teto de paginas no fim, %s adiada para o proximo ciclo",
                     "varredura completa" if reserva else "varredura")
            return None
        detalhes = max(0, detalhes_livres - contado.detalhes)
        if reserva:
            # a completa (quem passa `reserva`) tambem nao encosta na reserva
            # de detalhes: eles sao do anuncio novo das incrementais
            detalhes = max(
                0, detalhes - limites.DETALHES_RESERVADOS_PARA_INCREMENTAIS)
        return replace(
            self.cfg_efetiva,
            max_pages=min(self.cfg_efetiva.max_pages, paginas, por_turno),
            detail_budget_per_cycle=min(self.cfg_efetiva.detail_budget_per_cycle,
                                        detalhes))

    def _bloquear(self, search_id: int | None, exc: Exception, ja_cortou: bool) -> bool:
        """Pausa a busca e, no maximo uma vez por ciclo, corta o autofreio.

        Um corte por ciclo, e nao um por busca: o corte mede o Wallapop
        reclamando, e ele reclamou uma vez. Tres buscas topando no mesmo
        bloqueio derrubariam o fator ao piso de uma vez so.
        """
        with self._sf() as s:
            if search_id is not None:
                limites.bloquear_busca(s.get(Search, search_id))
            if not ja_cortou:
                primeiro_do_episodio = (
                    limites.fator_do_freio(s) == limites.FATOR_CHEIO)
                fator = limites.registrar_bloqueio(s)
                log.warning("bloqueado pelo wallapop (%s), autofreio em %d%%",
                            exc, fator)
                if primeiro_do_episodio:
                    notify_ops(
                        s,
                        f"Wallapop recusou uma requisicao ({exc}). O recuo "
                        f"automatico foi ativado e o ritmo caiu para {fator}%. "
                        "Novos bloqueios deste episodio nao serao repetidos.")
            s.commit()
        return True

    def _varredura_limpa(self, search_id: int) -> None:
        """Varredura sem bloqueio: esta busca volta ao nivel zero."""
        with self._sf() as s:
            search = s.get(Search, search_id)
            if search.block_level or search.blocked_until:
                limites.liberar_busca(search)
                s.commit()

    def _avaliar_bloqueio_geral(self, searches, bloqueadas: set[int]) -> None:
        """Todas as buscas paradas por tempo demais e o sinal de IP barrado."""
        if bloqueadas and len(bloqueadas) == len(searches):
            if self._bloqueio_geral_desde is None:
                self._bloqueio_geral_desde = self._clock()
            if not self._bloqueio_notificado:
                with self._sf() as s:
                    episodio_imediato_aberto = (
                        limites.fator_do_freio(s) < limites.FATOR_CHEIO)
                if episodio_imediato_aberto:
                    # O fator fica salvo no banco, portanto tambem impede que
                    # um restart transforme o mesmo episodio em outro alerta.
                    self._bloqueio_notificado = True
                    return
            parado = self._clock() - self._bloqueio_geral_desde
            if (parado >= self.cfg_efetiva.block_alert_minutes * 60
                    and not self._bloqueio_notificado):
                with self._sf() as s:
                    notify_ops(s, "Wallapop esta bloqueando todas as buscas. "
                                  "Varreduras pausadas com recuo progressivo, "
                                  "aviso quando normalizar.")
                    s.commit()
                self._bloqueio_notificado = True
            return
        if self._bloqueio_notificado:
            with self._sf() as s:
                notify_ops(s, "Wallapop voltou a responder, varreduras "
                              "normalizadas.")
                s.commit()
        self._bloqueio_geral_desde = None
        self._bloqueio_notificado = False

    def _avisar_uso_das_coletas(self) -> None:
        """Avisa 80% e 100% uma vez por faixa, dia e tipo de requisicao."""
        especificacoes = (
            ("Detalhes", limites.CHAVE_DETALHES_DIA,
             limites.resta_detalhes, "alerta_uso_detalhes_dia"),
            ("Vendedores", limites.CHAVE_VENDEDORES_DIA,
             limites.resta_vendedores, "alerta_uso_vendedores_dia"),
        )
        dia = today_madrid()
        with self._sf() as s:
            for rotulo, chave_teto, resta, chave_alerta in especificacoes:
                teto = limites.teto(s, chave_teto)
                if chave_teto == limites.CHAVE_VENDEDORES_DIA \
                        and limites.teto_configurado(s, chave_teto) <= 0:
                    continue
                usado = max(0, teto - resta(s))
                percentual = (100 * usado // teto) if teto else 0
                atingidas = [faixa for faixa in (80, 100)
                             if percentual >= faixa]
                if not atingidas:
                    continue
                marca, _, anterior = get_setting(s, chave_alerta).partition("|")
                anterior_num = int(anterior) if anterior.isdigit() else 0
                ultima = anterior_num if marca == dia else 0
                for faixa in atingidas:
                    if faixa <= ultima:
                        continue
                    if faixa == 100:
                        sufixo = "; o teto foi esgotado"
                    elif percentual >= 100:
                        sufixo = "; faixa ultrapassada neste ciclo"
                    else:
                        sufixo = "; ainda ha margem"
                    enfileirado = notify_ops(
                        s, f"{rotulo} do Wallapop em {faixa}% "
                        f"({usado}/{teto}){sufixo}.")
                    if enfileirado:
                        set_setting(s, chave_alerta, f"{dia}|{faixa}")
                    elif (chave_alerta, dia, faixa) not in self._sem_canal_logado:
                        # A faixa segue elegivel (o aviso sai quando o canal
                        # existir), mas o log fala uma vez: a cada ciclo de 5 s
                        # eram 49 linhas em 2 h.
                        self._sem_canal_logado.add((chave_alerta, dia, faixa))
                        log.warning(
                            "canal de operacoes nao configurado; aviso de "
                            "cota de %s em %d%% nao foi enfileirado",
                            rotulo.lower(), faixa)
            s.commit()

    def _registra_incremental(self, search_id: int, itens: int) -> None:
        self._incrementais_vazias[search_id] = (
            0 if itens else self._incrementais_vazias.get(search_id, 0) + 1)

    def _avaliar_feed_mudo(self, searches, bloqueadas: set[int]) -> None:
        """O feed emudeceu com "sucesso"? O modo de falha realista da API.

        Uma busca vazia e rotina (consulta estreita, madrugada). TODAS as buscas
        ativas devolvendo zero itens tres vezes seguidas, sem erro nenhum, e
        outra coisa: o contrato da API mudou e o normalizador esta lendo um
        campo que nao existe mais. Busca bloqueada ou com config invalida nao
        conta (`bloqueadas` carrega as duas): nenhuma das duas chegou a
        perguntar, e sem exclui-las `_incrementais_vazias` travaria em zero
        para sempre e nenhuma busca valida provaria o feed mudo.
        """
        vivas = [s for s in searches if s.id not in bloqueadas]
        mudas = [s for s in vivas
                 if self._incrementais_vazias.get(s.id, 0) >= limites.DEAD_MAN_RUNS]
        if vivas and len(mudas) == len(vivas):
            if not self._feed_mudo_notificado:
                with self._sf() as s:
                    notify_ops(s, "🪦 o feed emudeceu: 3 varreduras seguidas sem "
                                  "nenhum item; o contrato da API pode ter mudado")
                    s.commit()
                self._feed_mudo_notificado = True
        elif not mudas:
            self._feed_mudo_notificado = False

    def _alert_once(self, key: str, text: str, rotina: bool = False) -> None:
        with self._sf() as s:
            if get_setting(s, key) == today_madrid():
                return
            notify_ops(s, text, rotina=rotina)
            set_setting(s, key, today_madrid())
            s.commit()

    def _repontuar(self, heartbeat=None) -> None:
        """Acorda a espera por comparaveis (T1.22, achado F7).

        Depois da fila de IA de proposito: o lote deste ciclo acabou de
        alimentar a base, e a analise que estava esperando pode ja ter os
        comparaveis que faltavam.

        Guardado como a faxina, e nao cru como `process_pending`: este passo
        nao e urgente e vive de dados velhos, entao uma falha aqui pode custar
        uma volta, nunca a varredura ou a fila do ciclo.
        """
        try:
            repontuar_pendentes(self._sf, self.cfg_efetiva,
                                heartbeat=heartbeat or self._heartbeat)
        except Exception:
            log.exception("repontuacao da espera por comparaveis falhou "
                          "neste ciclo")

    def _check_backlog(self) -> None:
        with self._sf() as s:
            backlog = s.execute(select(func.count()).select_from(Analysis).where(
                Analysis.status == "pending")).scalar()
        if backlog and backlog >= self.cfg_efetiva.ai_backlog_alert:
            self._alert_once(
                "backlog_alert_date",
                f"Fila de IA com {backlog} anuncios pendentes (cotas esgotadas?). "
                f"Nada se perde, processo quando renovar.",
                rotina=True)

    def _maybe_backup(self) -> None:
        with self._sf() as s:
            last = get_setting(s, "last_backup_date")
        if last == today_madrid():
            return
        if now_madrid().hour < BACKUP_HORA:
            return
        run_backup(self.cfg_efetiva.db_path, self.cfg_efetiva.backup_dir,
                   self.cfg_efetiva.backup_keep)
        with self._sf() as s:
            set_setting(s, "last_backup_date", today_madrid())
            s.commit()

    def _faxina_de_espaco(self) -> None:
        """Poda, retencao e teto (app/retencao.py), num try so.

        Depois do backup de proposito: a copia do dia sai antes de qualquer
        exclusao, entao um defeito na purga tem de onde voltar mesmo com o
        acervo ja apagado.

        `cfg_efetiva` e nao `_cfg`: `retencao_dias`, `poda_payload_dias` e o
        teto sao editaveis pelo painel, e o `cfg` do boot faria o numero que o
        dono salva na tela ser exibido de volta e ignorado pela purga de
        verdade, sem erro e sem log. E a falha mais cara possivel aqui, porque
        parece que funcionou.

        Nenhuma destas rotinas e urgente e todas apagam: uma falha (banco
        travado, medicao indisponivel) custa uma rodada de faxina, nunca o
        ciclo de varredura.
        """
        try:
            with self._sf() as s:
                retencao.faxina_de_espaco(s, self.cfg_efetiva)
        except Exception:
            log.exception("faxina de espaco falhou neste ciclo")

    def _fotos(self) -> None:
        """Foto do alerta enviado: CDN de imagens, fora do RequestGate (nao e a
        API do Wallapop). Falha aqui custa a foto, nunca o ciclo."""
        try:
            if self._http_fotos is None:
                self._http_fotos = fotos.cliente_padrao()
            fotos.baixar_pendentes(self._sf, self.cfg_efetiva, self._http_fotos)
            self._heartbeat()
            fotos.limpar_fotos(self._sf, self.cfg_efetiva)
        except Exception:
            log.exception("fotos dos alertas falharam neste ciclo")


class LacoIA(threading.Thread):
    """O laco de IA (onda 9): fila de extracao, repontuacao e backlog.

    Thread propria para que a chamada de IA lenta nao pare as varreduras e a
    varredura longa nao pare a IA. Nao fala com o Wallapop: o estado que
    divide com o laco do Wallapop e so o banco e o `ProviderPool`, que tem
    trava por modelo (`app/ai/providers.py`). A config e o pool sao lidos do
    `Worker` a cada volta.

    Batida propria (`last_beat_at`), conferida pelo `Watchdog` como a do
    worker: um laco parado com o outro batendo era um processo "vivo" e
    meio morto.
    """

    def __init__(self, worker: Worker, stop_event=None,
                 intervalo_s: float = 5.0):
        super().__init__(daemon=True, name="ia")
        self._worker = worker
        self._intervalo_s = intervalo_s
        self.stop_event = stop_event or worker.stop_event
        self.last_beat_at: datetime | None = None

    def bater(self) -> None:
        self.last_beat_at = utcnow()

    def run(self) -> None:
        while not self._worker.config_pronta.wait(1.0):
            self.bater()
            if self.stop_event.is_set():
                return
        while not self.stop_event.is_set():
            self.bater()
            try:
                self._worker.volta_de_ia(self.bater)
            except Exception:
                log.exception("erro inesperado no laco de IA")
            self.bater()
            # Acorda antes quando a varredura enfileirou algo; o `clear` vem
            # depois da espera, entao um aviso dado durante a volta nao se
            # perde (a proxima espera retorna na hora).
            self._worker.acordar_ia.wait(self._intervalo_s)
            self._worker.acordar_ia.clear()


WATCHDOG_STALE_S = 600.0


def watchdog_stale(last_loop_at, now, threshold_s: float = WATCHDOG_STALE_S) -> bool:
    """True quando o loop do worker esta travado alem do limite."""
    if last_loop_at is None:
        return False
    return (now - last_loop_at).total_seconds() >= threshold_s


class Watchdog(threading.Thread):
    """Encerra o processo se o worker travar; o restart do Docker ressuscita.

    O healthcheck do Docker so marca unhealthy (compose nao reinicia por
    healthcheck); quem garante a volta e este watchdog encerrando o processo.

    Um worker que nunca completou o primeiro loop tambem e coberto (referencia
    = inicio do watchdog).

    `outros` sao os demais lacos com batida propria (`name` e
    `last_beat_at`: o `LacoIA` e o remetente do Telegram). Qualquer laco parado alem do limite
    encerra o processo: uma thread presa nao tem como ser morta sozinha em
    Python, e o restart do Docker e o conserto honesto.
    """

    def __init__(self, worker: Worker, exit_fn=None, stop_event=None,
                 check_every_s: float = 60.0, outros=()):
        super().__init__(daemon=True, name="watchdog")
        self._worker = worker
        self._outros = tuple(outros)
        self._exit_fn = exit_fn or (lambda: os._exit(1))
        self._check_every_s = check_every_s
        self.stop_event = stop_event or threading.Event()
        self._started_at = utcnow()
        self._last_check_at = self._started_at

    def run(self) -> None:
        while not self.stop_event.wait(self._check_every_s):
            try:
                self.check()
            except Exception:
                log.exception("erro no watchdog")

    def check(self) -> None:
        now = utcnow()
        check_gap_s = (now - self._last_check_at).total_seconds()
        self._last_check_at = now
        if check_gap_s > self._check_every_s * 3:
            return

        batidas = [("worker", self._worker.last_loop_at)]
        batidas += [(laco.name, laco.last_beat_at) for laco in self._outros]
        parados = [nome for nome, batida in batidas
                   if watchdog_stale(batida or self._started_at, now)]
        if parados:
            log.critical("laco %s travado ha mais de %.0fs, encerrando o "
                         "processo para o Docker reiniciar",
                         ", ".join(parados), WATCHDOG_STALE_S)
            # A pilha de cada thread vai para o log do contêiner: e ela que
            # diz ONDE o worker travou, sem precisar reproduzir fora da VPS.
            try:
                faulthandler.dump_traceback(file=sys.stderr, all_threads=True)
            except Exception:
                log.exception("nao consegui gravar a pilha das threads")
            self._exit_fn()
