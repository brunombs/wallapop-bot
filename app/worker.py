"""Agendador central. Uma thread, ciclos curtos, nenhuma excecao mata o loop."""
from __future__ import annotations

import logging
import os
import sqlite3
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from sqlalchemy import func, select

from app.ai.analyze import process_pending
from app.config import Config
from app.config_dinamica import assinatura_de_config, config_efetiva
from app.db import now_madrid, today_madrid, utcnow
from app.models import Analysis, Search
from app.settings_store import get_setting, set_setting
from app.sweeps import run_baseline, run_full_sweep, run_incremental
from app.telegram import notify_ops
from app.wallapop.client import WallapopBlocked, WallapopError, WallapopSchemaError

log = logging.getLogger(__name__)

_COOLDOWNS = (300.0, 900.0, 3600.0)


def incremental_due(search: Search, now: datetime) -> bool:
    if not search.baseline_done:
        return False
    if search.last_incremental_at is None:
        return True
    return now >= search.last_incremental_at + timedelta(
        minutes=search.interval_minutes)


def full_sweep_due(search: Search, madrid_now: datetime, hour: int) -> bool:
    if not search.baseline_done or madrid_now.hour < hour:
        return False
    if search.last_full_sweep_at is None:
        return True
    last_madrid = search.last_full_sweep_at.replace(
        tzinfo=timezone.utc).astimezone(madrid_now.tzinfo)
    return last_madrid.date() < madrid_now.date()


def run_backup(db_path: str, backup_dir: str, keep: int = 7) -> Path:
    directory = Path(backup_dir)
    directory.mkdir(parents=True, exist_ok=True)
    dest = directory / f"wallapop-{today_madrid()}.db"
    if dest.exists():
        dest.unlink()
    conn = sqlite3.connect(db_path)
    try:
        conn.execute("VACUUM INTO ?", (str(dest),))
    finally:
        conn.close()
    backups = sorted(directory.glob("wallapop-*.db"))
    for old in backups[:-keep]:
        old.unlink()
    return dest


def _pool_padrao(cfg: Config, sf):
    """Fabrica do pool de IA (import tardio para nao circular com providers)."""
    from app.ai.providers import ProviderPool

    return ProviderPool(cfg, sf)


class Worker(threading.Thread):
    def __init__(self, sf, cfg: Config, client, pool, stop_event=None,
                 clock=time.monotonic, pool_factory=None):
        super().__init__(daemon=True, name="worker")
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
        self.stop_event = stop_event or threading.Event()
        self.cooldown_until = 0.0
        self._block_level = 0
        self._block_since: float | None = None
        self._block_notified = False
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
        while not self.stop_event.wait(5.0):
            try:
                self.loop_once()
            except Exception:
                log.exception("erro inesperado no loop do worker")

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

    def loop_once(self) -> None:
        self._heartbeat()
        self._sync_config()
        if self._clock() >= self.cooldown_until:
            try:
                self._run_sweeps()
                self._clear_block()
            except WallapopBlocked as exc:
                self._on_blocked(str(exc))
            except WallapopSchemaError as exc:
                self._alert_once(
                    "schema_alert_date",
                    f"Wallapop mudou o formato da API, preciso de manutencao: {exc}")
            except WallapopError as exc:
                log.warning("wallapop indisponivel, tentando no proximo ciclo: %s", exc)
        process_pending(self._sf, self._pool, self.cfg_efetiva,
                        limit=self.cfg_efetiva.ai_budget_per_cycle)
        self._heartbeat()
        self._check_backlog()
        self._maybe_backup()
        self._heartbeat()

    def _run_sweeps(self) -> None:
        with self._sf() as s:
            searches = s.execute(select(Search).where(
                Search.active.is_(True),
                Search.archived.is_(False))).scalars().all()
        now = utcnow()
        madrid = now_madrid()
        for search in searches:
            if self.stop_event.is_set():
                return
            if not search.baseline_done:
                run_baseline(self._sf, self._client, search.id, self.cfg_efetiva)
            elif incremental_due(search, now):
                run_incremental(self._sf, self._client, search.id, self.cfg_efetiva)
            self._heartbeat()
        for search in searches:
            if self.stop_event.is_set():
                return
            if full_sweep_due(search, madrid, self.cfg_efetiva.full_sweep_hour):
                run_full_sweep(self._sf, self._client, search.id, self.cfg_efetiva)
            self._heartbeat()

    def _on_blocked(self, message: str) -> None:
        wait = _COOLDOWNS[min(self._block_level, len(_COOLDOWNS) - 1)]
        self._block_level += 1
        self.cooldown_until = self._clock() + wait
        if self._block_since is None:
            self._block_since = self._clock()
        blocked_for = self._clock() - self._block_since
        if (blocked_for >= self.cfg_efetiva.block_alert_minutes * 60
                and not self._block_notified):
            with self._sf() as s:
                notify_ops(s, f"Wallapop esta bloqueando ({message}). Varreduras "
                              f"pausadas com backoff progressivo, aviso quando "
                              f"normalizar.")
                s.commit()
            self._block_notified = True
        log.warning("bloqueado pelo wallapop (%s), esperando %.0fs", message, wait)

    def _clear_block(self) -> None:
        if self._block_notified:
            with self._sf() as s:
                notify_ops(s, "Wallapop voltou a responder, varreduras normalizadas.")
                s.commit()
        self._block_level = 0
        self._block_since = None
        self._block_notified = False

    def _alert_once(self, key: str, text: str) -> None:
        with self._sf() as s:
            if get_setting(s, key) == today_madrid():
                return
            notify_ops(s, text)
            set_setting(s, key, today_madrid())
            s.commit()

    def _check_backlog(self) -> None:
        with self._sf() as s:
            backlog = s.execute(select(func.count()).select_from(Analysis).where(
                Analysis.status == "pending")).scalar()
        if backlog and backlog >= self.cfg_efetiva.ai_backlog_alert:
            self._alert_once(
                "backlog_alert_date",
                f"Fila de IA com {backlog} anuncios pendentes (cotas esgotadas?). "
                f"Nada se perde, processo quando renovar.")

    def _maybe_backup(self) -> None:
        with self._sf() as s:
            last = get_setting(s, "last_backup_date")
        if last == today_madrid():
            return
        if now_madrid().hour < self.cfg_efetiva.full_sweep_hour:
            return
        run_backup(self.cfg_efetiva.db_path, self.cfg_efetiva.backup_dir,
                   self.cfg_efetiva.backup_keep)
        with self._sf() as s:
            set_setting(s, "last_backup_date", today_madrid())
            s.commit()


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
    """

    def __init__(self, worker: Worker, exit_fn=None, stop_event=None,
                 check_every_s: float = 60.0):
        super().__init__(daemon=True, name="watchdog")
        self._worker = worker
        self._exit_fn = exit_fn or (lambda: os._exit(1))
        self._check_every_s = check_every_s
        self.stop_event = stop_event or threading.Event()
        self._started_at = utcnow()

    def run(self) -> None:
        while not self.stop_event.wait(self._check_every_s):
            try:
                self.check()
            except Exception:
                log.exception("erro no watchdog")

    def check(self) -> None:
        reference = self._worker.last_loop_at or self._started_at
        if watchdog_stale(reference, utcnow()):
            log.critical("worker travado ha mais de %.0fs, encerrando o "
                         "processo para o Docker reiniciar", WATCHDOG_STALE_S)
            self._exit_fn()
