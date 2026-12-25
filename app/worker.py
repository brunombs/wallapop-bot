"""Main scheduler: the Wallapop loop, the AI loop and the watchdog. No exception kills a loop."""

from __future__ import annotations

import faulthandler
import logging
import os
import re
import sqlite3
import sys
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

from sqlalchemy import func, select

from app import avisos_coleta, fotos, limites, retencao
from app.ai.analyze import fila_pendente, process_pending, repontuar_pendentes
from app.assistente import no_idioma_do_dono
from app.config import Config
from app.config_dinamica import assinatura_de_config, config_efetiva
from app.db import MADRID, now_madrid, today_madrid, utcnow
from app.fila_vendedores import (
    SELLER_BACKFILL_INTERVAL_SECONDS,
    backfill_um_vendedor,
    processar_fila_vendedores,
    segundos_ate_proximo_vendedor,
)
from app.i18n import N_, _
from app.models import Analysis, Search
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

# One page per search per turn; the stored cursor keeps the rest, so every
# search gets a turn before a broad one goes deeper.
PAGINAS_POR_TURNO = 1
# Incremental: the top page always, plus one continuation page if budget allows.
PAGINAS_POR_TURNO_INCREMENTAL = 2

# Slow-step logging thresholds (INFO, then WARNING at half the watchdog limit).
# Only work time counts; the anti-ban queue pauses are subtracted.
ETAPA_LENTA_S = 30.0
ETAPA_MUITO_LENTA_S = 300.0


def incremental_due(search: Search, now: datetime) -> bool:
    """True if the search is due, with +-20% jitter.

    Without jitter, searches with the same interval would fire together in
    bursts, an easy pattern to detect. The jitter is deterministic (seeded by
    search, day and hour) so scheduling stays debuggable.
    """
    if not search.baseline_done:
        return False
    if search.last_incremental_at is None:
        return True
    ruido = limites.ruido_do_intervalo(search.id, now)
    return now >= search.last_incremental_at + timedelta(
        minutes=search.interval_minutes * (1 + ruido)
    )


# Madrid hour after which a backup of a day or longer runs.
BACKUP_HORA = 4
# Full sweeps are spread over this many hours ending at `full_sweep_hour`.
HORAS_DE_ESCALONAMENTO = 6


def full_sweep_due(search: Search, madrid_now: datetime, hour: int) -> bool:
    """One full sweep per day, counted from when the previous one finished.

    Using the start would make a sweep that crosses midnight due again the
    same day. `hour` is the latest start hour: each search starts between
    `hour - 5` and `hour` depending on its id, so `hour=0` still works.
    """
    hora = max(0, hour - (search.id or 0) % HORAS_DE_ESCALONAMENTO)
    if not search.baseline_done or madrid_now.hour < hora:
        return False
    if search.full_sweep_done_at is None:
        return True
    last_madrid = search.full_sweep_done_at.replace(tzinfo=UTC).astimezone(madrid_now.tzinfo)
    return last_madrid.date() < madrid_now.date()


def backup_devido(agora: datetime, ultimo: datetime | None, intervalo_h: int) -> bool:
    """Whether a backup is due; both times are in Madrid, `ultimo` None if none yet.

    Under a day it counts the hours since the last one. From a day up it counts
    whole calendar days and waits for `BACKUP_HORA`, so it runs at night.
    """
    intervalo_h = max(1, intervalo_h)
    if intervalo_h < 24:
        return ultimo is None or agora.astimezone(UTC) - ultimo.astimezone(UTC) >= timedelta(
            hours=intervalo_h
        )
    if agora.hour < BACKUP_HORA:
        return False
    return ultimo is None or (agora.date() - ultimo.date()).days >= intervalo_h // 24


_NOME_DE_BACKUP = re.compile(r"wallapop-(\d{4}-\d{2}-\d{2})(?:T(\d{4})(\d{2})?)?(?:-(\d+))?\.db")


def ordem_do_backup(path: Path) -> tuple:
    """Sort key by the moment in the name; the plain `wallapop-DATE.db` counts as 00:00."""
    achou = _NOME_DE_BACKUP.fullmatch(path.name)
    if not achou:
        return ("", "", 0, path.name)
    dia, hm, seg, seq = achou.groups()
    return (dia, (hm or "0000") + (seg or "00"), int(seq or 0), path.name)


def _destino_do_backup(directory: Path, com_hora: bool) -> Path:
    """A path that does not exist yet when the name carries the time."""
    agora = now_madrid()
    dia = today_madrid()
    if not com_hora:
        return directory / f"wallapop-{dia}.db"
    dest = directory / f"wallapop-{dia}{agora.strftime('T%H%M')}.db"
    if dest.exists():
        dest = directory / f"wallapop-{dia}{agora.strftime('T%H%M%S')}.db"
    n = 2
    while dest.exists():
        dest = directory / f"wallapop-{dia}{agora.strftime('T%H%M%S')}-{n}.db"
        n += 1
    return dest


def run_backup(db_path: str, backup_dir: str, keep: int = 7, *, com_hora: bool = False) -> Path:
    """Copy the database; `com_hora` keeps several copies in the same day apart."""
    directory = Path(backup_dir)
    directory.mkdir(parents=True, exist_ok=True)
    keep = max(1, keep)
    dest = _destino_do_backup(directory, com_hora)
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

        # Same directory, so the replace is atomic.
        os.replace(temporary, dest)

        backups = sorted(directory.glob("wallapop-*.db"), key=ordem_do_backup)
        for old in backups[:-keep]:
            if old != dest:
                old.unlink()
        return dest
    except Exception:
        temporary.unlink(missing_ok=True)
        raise


def _ultimo_backup(session) -> datetime | None:
    """When the last scheduled backup ran, in Madrid time."""
    gravado = get_setting(session, "last_backup_at")
    try:
        if gravado:
            return datetime.fromisoformat(gravado).replace(tzinfo=UTC).astimezone(MADRID)
        # Instances that predate the interval stored only the day.
        legado = get_setting(session, "last_backup_date")
        return datetime.fromisoformat(legado).replace(tzinfo=MADRID) if legado else None
    except ValueError:
        return None


class _ClienteContado:
    """Wraps the Wallapop client to meter the cycle's budget.

    Counts are per cycle, not per search: requests spent and items returned
    (zero items, even known ones, means the feed went silent). Each request is
    debited in the database before it is sent, so a watchdog kill cannot reset
    the spend and let a crash-looping process exceed the cap.
    """

    def __init__(self, alvo, sf):
        self._alvo = alvo
        self._sf = sf
        self.paginas = 0
        self.detalhes = 0
        self.vendedores = 0
        self.itens = 0
        self._paginas_do_ciclo: dict[tuple, tuple[list, str | None]] = {}

    def _debita(self, paginas: int = 0, detalhes: int = 0) -> None:
        with self._sf() as s:
            limites.registrar_consumo(s, paginas=paginas, detalhes=detalhes)
            s.commit()

    def search_page(self, params, next_page=None):
        chave = (tuple(sorted(params.items())), next_page)
        if chave in self._paginas_do_ciclo:
            items, token = self._paginas_do_ciclo[chave]
            # `itens` counts cached reads too; `paginas` counts real requests.
            self.itens += len(items)
            return items, token
        # Debit first: a request that raises still hit Wallapop.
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

    # Seller lookups use their own bucket (see `limites.resta_vendedores`).
    def _debita_vendedor_se_couber(self) -> bool:
        """Reserve one seller call if the quota allows it."""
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
    """Build the AI provider pool (late import avoids a circular import)."""
    from app.ai.providers import ProviderPool

    return ProviderPool(cfg, sf)


@dataclass
class _Rodada:
    """State shared by the searches of one sweep round."""

    contado: _ClienteContado
    paginas_livres: int
    detalhes_livres: int
    reserva: int
    agora: datetime
    bloqueadas: set[int]
    config_invalida: set[int] = field(default_factory=set)
    # The brake was already lowered in this round.
    cortou: bool = False
    # A seller lookup was blocked mid-round: skip the remaining sweeps.
    parar: bool = False


class Worker(threading.Thread):
    """The Wallapop loop: sweeps, sellers, ops alerts and maintenance.

    With `ia_separada=True` the AI queue runs in `LacoIA` instead, so a stuck
    LLM call cannot stall sweeps and vice versa. All Wallapop traffic stays in
    this thread, so the anti-ban cap, the brake and the `RequestGate` have a
    single owner. `loop_once()` is still the full round, AI included (used by
    tests and scripts).
    """

    def __init__(
        self,
        sf,
        cfg: Config,
        client,
        pool,
        stop_event=None,
        clock=time.monotonic,
        pool_factory=None,
        gate=None,
        ia_separada: bool = False,
    ):
        super().__init__(daemon=True, name="worker")
        self.ia_separada = ia_separada
        # Set by the sweep to wake the AI loop early.
        self.acordar_ia = threading.Event()
        # Up while a collection runs, the only time peers can join an AI batch.
        self.coletando = threading.Event()
        # Set after the first DB config read; the AI loop waits for it because
        # in production the DB config overrides the environment.
        self.config_pronta = threading.Event()
        self._sf = sf
        self._cfg = cfg
        # Environment config overlaid with DB settings, refreshed every loop.
        self.cfg_efetiva = cfg
        self._client = client
        self._pool = pool
        # Swapped by this thread, read by the web routes and the Telegram poller.
        self._pool_lock = threading.Lock()
        self._pool_factory = pool_factory or _pool_padrao
        # Signature of the config the pool was built with; rebuild only on change.
        self._assinatura = assinatura_de_config(getattr(pool, "cfg", cfg))
        self._clock = clock
        # Only used to subtract queue pauses from slow-step timings.
        self._gate = gate
        self.stop_event = stop_event or threading.Event()
        # Consecutive empty incrementals per search. In memory only, so a
        # restart re-arms the detector on the quiet side.
        self._incrementais_vazias: dict[int, int] = {}
        self._feed_mudo_notificado = False
        self._teto_notificado = False
        self._sem_canal_logado: set[tuple[str, str, int]] = set()
        self._sweep_offset = 0
        self._ultimo_backfill_vendedor: float | None = None
        self.last_loop_at: datetime | None = None

    @property
    def pool(self):
        """The current AI pool. Always read it here: it is rebuilt when keys change."""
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
        """One round of this thread, skipping AI when it has its own loop."""
        self.loop_once(ia=not self.ia_separada)

    def volta_de_ia(self, heartbeat, *, janela_lote_s: float = 0.0) -> None:
        """One AI round: queue, rescoring and backlog alert.

        Config and pool are refreshed by the Wallapop loop (`_sync_config`).
        When `janela_lote_s` > 0, small ready batches wait briefly while a
        collection runs, so details landing from the same sweep share a single
        LLM request.
        """
        if self._lote_pronto(janela_lote_s):
            with self._etapa("fila de IA"):
                process_pending(
                    self._sf,
                    self.pool,
                    self.cfg_efetiva,
                    limit=self.cfg_efetiva.ai_budget_per_cycle,
                    heartbeat=heartbeat,
                )
        heartbeat()
        with self._etapa("repontuacao"):
            self._repontuar(heartbeat)
        heartbeat()
        self._check_backlog()

    def _lote_pronto(self, janela_lote_s: float) -> bool:
        """False only while a collection may still grow the batch.

        Even then a full batch, or an oldest item past the window, goes out.
        """
        if janela_lote_s <= 0 or not self.coletando.is_set():
            return True
        lote = max(1, self.cfg_efetiva.ai_batch_size)
        with self._sf() as s:
            prontas = fila_pendente().with_only_columns(Analysis.created_at)
            datas = list(s.execute(prontas.order_by(Analysis.created_at).limit(lote)).scalars())
        if not datas or len(datas) >= lote:
            return True
        idade_s = (utcnow() - datas[0]).total_seconds()
        return idade_s >= janela_lote_s

    def _heartbeat(self) -> None:
        self.last_loop_at = utcnow()

    def _sync_config(self) -> None:
        """Reload config from the DB and rebuild the AI pool only if it changed.

        Rebuilding every cycle would drop the pool's in-memory spacing and
        backoff state and hit a provider that just refused.
        """
        try:
            with self._sf() as s:
                self.cfg_efetiva = config_efetiva(s, self._cfg)
            assinatura = assinatura_de_config(self.cfg_efetiva)
        except Exception:
            # Keep the previous config rather than lose the cycle.
            log.exception("nao consegui ler a configuracao do banco")
            return
        if assinatura == self._assinatura:
            return
        try:
            novo = self._pool_factory(self.cfg_efetiva, self._sf)
        except Exception:
            # A broken model chain must not stop sweeps; record the signature
            # so the rebuild is not retried every cycle.
            log.exception("configuracao de IA invalida no banco, seguindo com a anterior")
            self._assinatura = assinatura
            return
        with self._pool_lock:
            self._pool = novo
        self._assinatura = assinatura
        log.info("chaves de IA mudaram no painel, pool de IA reconstruido")

    @contextmanager
    def _etapa(self, nome: str):
        """Time a cycle step and log it only when slow."""
        inicio = self._clock()
        fila_antes = self._espera_na_fila()
        try:
            yield
        finally:
            duracao = self._clock() - inicio
            pausa = self._espera_na_fila() - fila_antes
            trabalho = duracao - pausa
            if trabalho >= ETAPA_LENTA_S:
                nivel = logging.WARNING if trabalho >= ETAPA_MUITO_LENTA_S else logging.INFO
                log.log(
                    nivel,
                    "etapa lenta do ciclo: %s levou %.1f s (%.1f s de pausa da fila)",
                    nome,
                    duracao,
                    pausa,
                )

    def _espera_na_fila(self) -> float:
        return self._gate.espera_acumulada() if self._gate is not None else 0.0

    def loop_once(self, ia: bool = True) -> None:
        """One full round. `ia=False` when the AI runs in `LacoIA`."""
        self._heartbeat()
        self._sync_config()
        # Even if the read failed: the AI loop keeps the previous config.
        self.config_pronta.set()
        with self._sf() as s:
            limites.relaxar_freio(s)
            pausada = limites.coleta_pausada_ate(s) is not None
            self._verificar_coleta_parada(s)
            s.commit()
        if ia:
            with self._etapa("fila de IA"):
                process_pending(
                    self._sf,
                    self.pool,
                    self.cfg_efetiva,
                    limit=self.cfg_efetiva.ai_budget_per_cycle,
                    heartbeat=self._heartbeat,
                )
            self._heartbeat()
        if not pausada and not self._coletar():
            return
        if ia:
            with self._etapa("repontuacao"):
                self._repontuar()
            self._heartbeat()
            self._check_backlog()
        with self._etapa("manutencao"):
            self._maybe_backup()
            # The backup is slow; beat so it and the cleanup do not add up.
            self._heartbeat()
            self._faxina_de_espaco()
            self._fotos(pausada)
        self._heartbeat()

    def _verificar_coleta_parada(self, s) -> None:
        ha_buscas = (
            s.execute(
                select(Search.id)
                .where(Search.active.is_(True), Search.archived.is_(False))
                .limit(1)
            ).first()
            is not None
        )
        avisos_coleta.verificar_coleta_parada(s, utcnow(), ha_buscas)

    def _coletar(self) -> bool:
        """Sellers and sweeps. False if Wallapop blocked the seller queue."""
        self.coletando.set()
        try:
            if not self._vendedores_e_varreduras():
                return False
        finally:
            # Lowered first, so the woken AI loop closes the batch.
            self.coletando.clear()
            self.acordar_ia.set()
        self._avisar_uso_das_coletas()
        self._heartbeat()
        return True

    def _vendedores_e_varreduras(self) -> bool:
        contado = _ClienteContado(self._client, self._sf)
        with self._etapa("vendedores"):
            try:
                processar_fila_vendedores(self._sf, contado)
                self._heartbeat()
                agora = self._clock()
                if (
                    self._ultimo_backfill_vendedor is None
                    or agora - self._ultimo_backfill_vendedor >= SELLER_BACKFILL_INTERVAL_SECONDS
                ):
                    self._ultimo_backfill_vendedor = agora
                    backfill_um_vendedor(self._sf, contado)
            except WallapopBlocked as exc:
                self._bloquear(None, exc, False)
                self._heartbeat()
                return False
        with self._etapa("varreduras"):
            self._run_sweeps()
        return True

    def _ler_buscas_e_saldo(self) -> tuple[list[Search], int, int]:
        """Return (active searches, pages left, details left)."""
        with self._sf() as s:
            searches = (
                s.execute(
                    select(Search)
                    .where(Search.active.is_(True), Search.archived.is_(False))
                    .order_by(Search.id)
                )
                .scalars()
                .all()
            )
            return searches, limites.resta_paginas(s), limites.resta_detalhes(s)

    def _rodiziar(self, searches: list[Search]) -> list[Search]:
        """Start each round from the next search."""
        desloc = self._sweep_offset % len(searches)
        self._sweep_offset = (desloc + 1) % len(searches)
        return searches[desloc:] + searches[:desloc]

    def _run_sweeps(self) -> None:
        searches, paginas_livres, detalhes_livres = self._ler_buscas_e_saldo()
        if not searches:
            return
        searches = self._rodiziar(searches)
        now = utcnow()
        madrid = now_madrid()
        # Computed before any early return, so the global block check sees it.
        bloqueadas = {s.id for s in searches if limites.busca_bloqueada(s, now)}
        if paginas_livres <= 0:
            # No other detector notices an exhausted cap (heartbeats continue),
            # so alert explicitly.
            self._avisar_teto_esgotado()
            return
        self._teto_notificado = False
        rodada = _Rodada(
            reserva=limites.reserva_para_incrementais([b.interval_minutes for b in searches], now),
            # One metered client per cycle, so the cap is not multiplied by the
            # number of searches.
            contado=_ClienteContado(self._client, self._sf),
            paginas_livres=paginas_livres,
            detalhes_livres=detalhes_livres,
            agora=now,
            bloqueadas=bloqueadas,
        )
        try:
            if not self._varrer_rapidas(searches, rodada):
                return
            if not self._varrer_completas(searches, madrid, rodada):
                return
        finally:
            self._heartbeat()
        self._avaliar_feed_mudo(searches, bloqueadas | rodada.config_invalida)

    def _varrer_rapidas(self, searches: list[Search], rodada: _Rodada) -> bool:
        """Baselines and incrementals. False if the app is stopping."""
        for search in searches:
            if self.stop_event.is_set():
                return False
            if rodada.parar:
                break
            if search.id in rodada.bloqueadas:
                continue
            cfg_da_vez = self._cfg_da_vez(
                rodada.paginas_livres, rodada.detalhes_livres, rodada.contado
            )
            if cfg_da_vez is None:
                break
            with self._falhas_da_busca(
                search.id,
                rodada,
                "wallapop indisponivel na busca %s, tentando no proximo ciclo: %s",
                "configuracao invalida na busca %s; as demais seguem normalmente: %s",
            ):
                self._varrer_rapida(search, cfg_da_vez, rodada)
            self._heartbeat()
            if self._vendedores_vencidos(rodada.contado, rodada.cortou):
                rodada.cortou = rodada.parar = True
                break
        return True

    def _varrer_rapida(self, search: Search, cfg_da_vez: Config, rodada: _Rodada) -> None:
        if not search.baseline_done:
            run_baseline(self._sf, rodada.contado, search.id, cfg_da_vez, heartbeat=self._heartbeat)
            self._varredura_limpa(search.id)
        elif incremental_due(search, rodada.agora):
            self._varrer_incremental(search.id, rodada)

    def _varrer_incremental(self, search_id: int, rodada: _Rodada) -> None:
        # The top page always runs; continuation uses spare budget.
        folga = rodada.paginas_livres - rodada.contado.paginas - rodada.reserva
        por_turno = (
            PAGINAS_POR_TURNO_INCREMENTAL
            if folga >= PAGINAS_POR_TURNO_INCREMENTAL
            else PAGINAS_POR_TURNO
        )
        # Never None here: the caller already found pages left without a reserve.
        cfg_incr = self._cfg_da_vez(
            rodada.paginas_livres, rodada.detalhes_livres, rodada.contado, por_turno=por_turno
        )
        antes = rodada.contado.itens
        run_incremental(self._sf, rodada.contado, search_id, cfg_incr, heartbeat=self._heartbeat)
        self._registra_incremental(search_id, rodada.contado.itens - antes)
        # Only a search that actually swept resets its block level.
        self._varredura_limpa(search_id)

    def _varrer_completas(self, searches: list[Search], madrid: datetime, rodada: _Rodada) -> bool:
        """Daily full sweeps that are due. False if the app is stopping."""
        for search in searches:
            if self.stop_event.is_set():
                return False
            if rodada.parar:
                break
            if search.id in rodada.bloqueadas or not full_sweep_due(
                search, madrid, self.cfg_efetiva.full_sweep_hour
            ):
                continue
            cfg_da_vez = self._cfg_da_vez(
                rodada.paginas_livres,
                rodada.detalhes_livres,
                rodada.contado,
                reserva=rodada.reserva,
            )
            if cfg_da_vez is None:
                break
            with self._falhas_da_busca(
                search.id,
                rodada,
                "wallapop indisponivel na varredura completa da busca %s: %s",
                "configuracao invalida na varredura completa da "
                "busca %s; as demais seguem normalmente: %s",
            ):
                run_full_sweep(
                    self._sf, rodada.contado, search.id, cfg_da_vez, heartbeat=self._heartbeat
                )
                self._varredura_limpa(search.id)
            self._heartbeat()
            if self._vendedores_vencidos(rodada.contado, rodada.cortou):
                rodada.cortou = True
                break
        return True

    @contextmanager
    def _falhas_da_busca(
        self, search_id: int, rodada: _Rodada, aviso_indisponivel: str, aviso_config: str
    ):
        """Contain one search's known failures so the round goes on."""
        try:
            yield
        except WallapopBlocked as exc:
            rodada.cortou = self._bloquear(search_id, exc, rodada.cortou)
            rodada.bloqueadas.add(search_id)
            # The whole collection is paused now; the rest of the round waits too.
            rodada.parar = True
        except WallapopSchemaError as exc:
            self._alert_once(
                "schema_alert_date",
                N_("Wallapop mudou o formato da API, preciso de manutencao: %(erro)s"),
                erro=exc,
            )
        except WallapopError as exc:
            log.warning(aviso_indisponivel, search_id, exc)
        except SearchConfigError as exc:
            rodada.config_invalida.add(search_id)
            log.warning(aviso_config, search_id, exc)

    def _vendedores_vencidos(self, contado, ja_cortou: bool) -> bool:
        """Run due seller lookups between searches.

        Alerts in `waiting_seller` have a 120 s deadline, shorter than a full
        round of sweeps. Returns True if Wallapop blocked the lookup; the
        caller then stops this round.
        """
        try:
            if segundos_ate_proximo_vendedor(self._sf) != 0:
                return False
            processar_fila_vendedores(self._sf, contado)
        except WallapopBlocked as exc:
            self._bloquear(None, exc, ja_cortou)
            return True
        except Exception:
            # Costs the lookup only; the next round retries.
            log.exception("fila de vendedores falhou entre as buscas")
        finally:
            self._heartbeat()
        return False

    def _avisar_teto_esgotado(self) -> None:
        """Alert once per episode; re-armed when budget is available again."""
        if self._teto_notificado:
            return
        with self._sf() as s:
            if limites.coleta_pausada_ate(s) is not None:
                # The block pause is the cause; this alert would only confuse it.
                return
            estado = limites.estado_freio(s)
            with no_idioma_do_dono(s):
                notify_ops(
                    s,
                    _(
                        "Teto de paginas esgotado nesta janela (freio em %(fator)s%%): "
                        "nenhuma varredura, e portanto nenhum alerta, ate a janela virar.",
                        fator=estado["fator"],
                    ),
                )
            s.commit()
        self._teto_notificado = True
        log.warning("teto de paginas esgotado nesta janela, nenhuma varredura")

    def _cfg_da_vez(
        self,
        paginas_livres: int,
        detalhes_livres: int,
        contado,
        reserva: int = 0,
        por_turno: int = PAGINAS_POR_TURNO,
    ) -> Config | None:
        """Config for this sweep, trimmed to the remaining budget, or None.

        The remainder is recomputed per search from what the cycle has spent.
        `reserva` is the page floor a full sweep must leave for incrementals;
        it also applies the daily detail reserve.
        """
        paginas = paginas_livres - contado.paginas - reserva
        if paginas <= 0:
            log.info(
                "teto de paginas no fim, %s adiada para o proximo ciclo",
                "varredura completa" if reserva else "varredura",
            )
            return None
        detalhes = max(0, detalhes_livres - contado.detalhes)
        if reserva:
            detalhes = max(0, detalhes - limites.DETALHES_RESERVADOS_PARA_INCREMENTAIS)
        return replace(
            self.cfg_efetiva,
            max_pages=min(self.cfg_efetiva.max_pages, paginas, por_turno),
            detail_budget_per_cycle=min(self.cfg_efetiva.detail_budget_per_cycle, detalhes),
        )

    def _bloquear(self, search_id: int | None, exc: Exception, ja_cortou: bool) -> bool:
        """Pause the search and lower the auto-brake at most once per cycle.

        Several searches hitting the same block would otherwise drop the
        factor to the floor at once.
        """
        with self._sf() as s:
            if search_id is not None:
                limites.bloquear_busca(s.get(Search, search_id))
            if not ja_cortou:
                fator = limites.registrar_bloqueio(s)
                ate = limites.pausar_coleta(s)
                log.warning(
                    "bloqueado pelo wallapop (%s), autofreio em %d%%, coleta pausada ate %s UTC",
                    exc,
                    fator,
                    ate.strftime("%H:%M"),
                )
                avisos_coleta.avisar_pausa(s, exc, ate, limites.nivel_da_pausa(s), utcnow())
            s.commit()
        return True

    def _varredura_limpa(self, search_id: int) -> None:
        """Reset the search's block level after a clean sweep."""
        with self._sf() as s:
            search = s.get(Search, search_id)
            if search.block_level or search.blocked_until:
                limites.liberar_busca(search)
            limites.liberar_pausa(s)
            avisos_coleta.registrar_varredura_ok(s, utcnow())
            s.commit()

    def _avisar_uso_das_coletas(self) -> None:
        """Alert at 80% and 100% once per threshold, day and request type."""
        especificacoes = (
            (
                N_("Detalhes"),
                limites.CHAVE_DETALHES_DIA,
                limites.resta_detalhes,
                "alerta_uso_detalhes_dia",
            ),
            (
                N_("Vendedores"),
                limites.CHAVE_VENDEDORES_DIA,
                limites.resta_vendedores,
                "alerta_uso_vendedores_dia",
            ),
        )
        dia = today_madrid()
        with self._sf() as s:
            for rotulo, chave_teto, resta, chave_alerta in especificacoes:
                teto = limites.teto(s, chave_teto)
                if (
                    chave_teto == limites.CHAVE_VENDEDORES_DIA
                    and limites.teto_configurado(s, chave_teto) <= 0
                ):
                    continue
                usado = max(0, teto - resta(s))
                percentual = (100 * usado // teto) if teto else 0
                atingidas = [faixa for faixa in (80, 100) if percentual >= faixa]
                if not atingidas:
                    continue
                marca, _sep, anterior = get_setting(s, chave_alerta).partition("|")
                anterior_num = int(anterior) if anterior.isdigit() else 0
                ultima = anterior_num if marca == dia else 0
                for faixa in atingidas:
                    if faixa <= ultima:
                        continue
                    with no_idioma_do_dono(s):
                        if faixa == 100:
                            sufixo = _("o teto foi esgotado")
                        elif percentual >= 100:
                            sufixo = _("faixa ultrapassada neste ciclo")
                        else:
                            sufixo = _("ainda ha margem")
                        enfileirado = notify_ops(
                            s,
                            _(
                                "%(tipo)s do Wallapop em %(faixa)s%% (%(usado)s/%(teto)s); "
                                "%(situacao)s.",
                                tipo=_(rotulo),
                                faixa=faixa,
                                usado=usado,
                                teto=teto,
                                situacao=sufixo,
                            ),
                        )
                    if enfileirado:
                        set_setting(s, chave_alerta, f"{dia}|{faixa}")
                    elif (chave_alerta, dia, faixa) not in self._sem_canal_logado:
                        # Still eligible later; log only once.
                        self._sem_canal_logado.add((chave_alerta, dia, faixa))
                        log.warning(
                            "canal de operacoes nao configurado; aviso de "
                            "cota de %s em %d%% nao foi enfileirado",
                            rotulo.lower(),
                            faixa,
                        )
            s.commit()

    def _registra_incremental(self, search_id: int, itens: int) -> None:
        self._incrementais_vazias[search_id] = (
            0 if itens else self._incrementais_vazias.get(search_id, 0) + 1
        )

    def _avaliar_feed_mudo(self, searches, bloqueadas: set[int]) -> None:
        """Detect a feed that silently returns nothing.

        One empty search is routine. Every live search returning zero items
        several times in a row, without errors, suggests the API contract
        changed. Blocked and misconfigured searches are excluded since they
        never queried.
        """
        vivas = [s for s in searches if s.id not in bloqueadas]
        mudas = [
            s for s in vivas if self._incrementais_vazias.get(s.id, 0) >= limites.DEAD_MAN_RUNS
        ]
        if vivas and len(mudas) == len(vivas):
            if not self._feed_mudo_notificado:
                with self._sf() as s:
                    with no_idioma_do_dono(s):
                        notify_ops(
                            s,
                            _(
                                "🪦 o feed emudeceu: 3 varreduras seguidas sem nenhum item; "
                                "o contrato da API pode ter mudado"
                            ),
                        )
                    s.commit()
                self._feed_mudo_notificado = True
        elif not mudas:
            self._feed_mudo_notificado = False

    def _alert_once(self, key: str, mensagem: str, rotina: bool = False, **valores) -> None:
        with self._sf() as s:
            if get_setting(s, key) == today_madrid():
                return
            with no_idioma_do_dono(s):
                notify_ops(s, _(mensagem, **valores), rotina=rotina)
            set_setting(s, key, today_madrid())
            s.commit()

    def _repontuar(self, heartbeat=None) -> None:
        """Rescore analyses waiting for comparables.

        Runs after the AI queue, which may have just added them. A failure only
        costs this round.
        """
        try:
            repontuar_pendentes(self._sf, self.cfg_efetiva, heartbeat=heartbeat or self._heartbeat)
        except Exception:
            log.exception("repontuacao da espera por comparaveis falhou neste ciclo")

    def _check_backlog(self) -> None:
        with self._sf() as s:
            backlog = s.execute(
                select(func.count()).select_from(Analysis).where(Analysis.status == "pending")
            ).scalar()
        if backlog and backlog >= self.cfg_efetiva.ai_backlog_alert:
            self._alert_once(
                "backlog_alert_date",
                N_(
                    "Fila de IA com %(num)s anuncios pendentes (cotas esgotadas?). "
                    "Nada se perde, processo quando renovar."
                ),
                rotina=True,
                num=backlog,
            )

    def _maybe_backup(self) -> None:
        cfg = self.cfg_efetiva
        agora = now_madrid()
        with self._sf() as s:
            ultimo = _ultimo_backup(s)
        if not backup_devido(agora, ultimo, cfg.backup_intervalo_horas):
            return
        run_backup(
            cfg.db_path,
            cfg.backup_dir,
            cfg.backup_keep,
            com_hora=cfg.backup_intervalo_horas < 24,
        )
        with self._sf() as s:
            set_setting(s, "last_backup_at", agora.astimezone(UTC).replace(tzinfo=None).isoformat())
            s.commit()

    def _faxina_de_espaco(self) -> None:
        """Pruning, retention and disk cap (app/retencao.py).

        Runs after the backup, so a purge bug can be recovered. Uses
        `cfg_efetiva` because these limits are editable in the panel. A failure
        only costs this round.
        """
        try:
            with self._sf() as s:
                retencao.faxina_de_espaco(s, self.cfg_efetiva)
        except Exception:
            log.exception("faxina de espaco falhou neste ciclo")

    def _fotos(self, pausada: bool) -> None:
        """Download photos of sent alerts through the API's browser session and queue."""
        try:
            if not pausada:
                fotos.baixar_pendentes(self._sf, self.cfg_efetiva, self._client.imagens())
                self._heartbeat()
            fotos.limpar_fotos(self._sf, self.cfg_efetiva)
        except WallapopBlocked as exc:
            self._bloquear(None, exc, False)
        except Exception:
            log.exception("fotos dos alertas falharam neste ciclo")


class LacoIA(threading.Thread):
    """The AI loop: extraction queue, rescoring and backlog alert.

    An incomplete batch waits up to `janela_lote_s` only while the Wallapop
    loop is collecting.

    Never talks to Wallapop; it shares only the database and the
    `ProviderPool` (locked per model) with the Wallapop loop. Has its own
    heartbeat, checked by the `Watchdog`.
    """

    def __init__(
        self,
        worker: Worker,
        stop_event=None,
        intervalo_s: float = 5.0,
        janela_lote_s: float = 25.0,
    ):
        super().__init__(daemon=True, name="ia")
        self._worker = worker
        self._intervalo_s = intervalo_s
        self._janela_lote_s = janela_lote_s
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
                self._worker.volta_de_ia(self.bater, janela_lote_s=self._janela_lote_s)
            except Exception:
                log.exception("erro inesperado no laco de IA")
            self.bater()
            # Clear after waiting, so a wake-up sent during the round is not lost.
            self._worker.acordar_ia.wait(self._intervalo_s)
            self._worker.acordar_ia.clear()


WATCHDOG_STALE_S = 600.0


def watchdog_stale(last_loop_at, now, threshold_s: float = WATCHDOG_STALE_S) -> bool:
    """True when the loop's last heartbeat is older than the threshold."""
    if last_loop_at is None:
        return False
    return (now - last_loop_at).total_seconds() >= threshold_s


class Watchdog(threading.Thread):
    """Exit the process if any loop stalls; Docker's restart policy brings it back.

    The Docker healthcheck only marks the container unhealthy, and a stuck
    Python thread cannot be killed on its own. `outros` are the other loops
    with `name` and `last_beat_at`. A loop that never beat is measured from
    the watchdog's start.
    """

    def __init__(
        self, worker: Worker, exit_fn=None, stop_event=None, check_every_s: float = 60.0, outros=()
    ):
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
        parados = [
            nome for nome, batida in batidas if watchdog_stale(batida or self._started_at, now)
        ]
        if parados:
            log.critical(
                "laco %s travado ha mais de %.0fs, encerrando o processo para o Docker reiniciar",
                ", ".join(parados),
                WATCHDOG_STALE_S,
            )
            # Dump every thread's stack to show where it got stuck.
            try:
                faulthandler.dump_traceback(file=sys.stderr, all_threads=True)
            except Exception:
                log.exception("nao consegui gravar a pilha das threads")
            self._exit_fn()
