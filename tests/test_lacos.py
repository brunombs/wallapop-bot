"""The Wallapop loop and the AI loop run without waiting for each other.

Each test reproduces a defect that only exists with two threads: a counter that
loses increments, a violated model interval, a duplicate alert that breaks the
batch, a watchdog blind to a stuck loop, and collection blocked behind the AI
(or the reverse).
"""

from __future__ import annotations

import threading
import time
from dataclasses import replace
from datetime import timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import text

import app.limites as limites
import app.worker as worker_mod
from app.ai.analyze import fila_pendente
from app.ai.providers import ProviderPool
from app.db import make_engine, utcnow
from app.models import Analysis, Listing, Notification, ProviderState, Search
from app.settings_store import set_setting
from app.telegram import enqueue_alert
from app.wallapop.client import WallapopBlocked
from app.worker import LacoIA, Watchdog, Worker
from tests.factories import make_listing, make_search
from tests.fakes import FakePool, FakeWallapopClient, item

ESPERA_S = 5.0


def _worker(sf, cfg, client=None, **kw):
    return Worker(
        sf,
        replace(cfg, full_sweep_hour=0),
        client=client or FakeWallapopClient(pages=[[]]),
        pool=FakePool([]),
        **kw,
    )


def _laco(worker):
    """The AI loop already released, as after the worker's first pass."""
    worker.config_pronta.set()
    return LacoIA(worker, stop_event=worker.stop_event, intervalo_s=0.01)


# ------------------------------------------------------------ AI quota ----


class _HttpQueAnota:
    """Always answers the same JSON and records when each call went out."""

    def __init__(self):
        self.inicios: list[float] = []
        self._lock = threading.Lock()

    def post(self, url, json=None, headers=None, timeout=None):
        with self._lock:
            self.inicios.append(time.monotonic())
        return SimpleNamespace(
            status_code=200,
            headers={},
            text="",
            json=lambda: {"candidates": [{"content": {"parts": [{"text": '{"ok": 1}'}]}}]},
        )


def test_duas_threads_no_mesmo_modelo_respeitam_o_intervalo_e_somam_a_cota(sf, cfg):
    """Two threads on the same model respect the interval and both count quota.

    Without a lock both threads read `_last_call` together and fire together,
    and the read-add-write on `ProviderState.used` loses a call.
    """
    http = _HttpQueAnota()
    pool = ProviderPool(
        replace(cfg, gemini_api_key="gk", gemini_analyze_models="g:100:0.3"), sf, http=http
    )
    largada = threading.Barrier(2)

    def chama():
        largada.wait()
        for _ in range(2):
            pool.complete_json(pool.chain_analyze, "s", "u")

    threads = [threading.Thread(target=chama) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=10)

    inicios = sorted(http.inicios)
    assert len(inicios) == 4
    intervalos = [b - a for a, b in zip(inicios, inicios[1:], strict=False)]
    assert min(intervalos) >= 0.28, intervalos
    with sf() as s:
        assert s.get(ProviderState, "g").used == 4


# ------------------------------------------------------ Telegram queue ----


def test_mesmo_par_enfileirado_por_duas_sessoes_nao_derruba_a_segunda(sf):
    """AI and price drop enqueueing the same (listing, search) at once.

    The second session cannot see the first one's uncommitted row; a blind
    INSERT would hit the unique index and the rollback would drop the rest of
    the `_resolver` batch. The upsert must wait and reuse the first row.
    """
    with sf() as s:
        search = make_search(s)
        listing = make_listing(s, search)
        analysis = Analysis(listing_id=listing.id, trigger="new", status="done", score=90)
        s.add(analysis)
        s.commit()
        ids = (listing.id, search.id, analysis.id)

    def carrega(s):
        return (s.get(Listing, ids[0]), s.get(Analysis, ids[2]), s.get(type(search), ids[1]))

    # Two connections already open in the pool, as in production. A new
    # connection runs the opening PRAGMAs (`app.db._pragmas`), which wait for the
    # write lock and would block before the race point.
    aquece = [sf(), sf()]
    for sessao in aquece:
        sessao.execute(text("SELECT 1"))
    for sessao in aquece:
        sessao.close()

    primeira = sf()
    lst, ana, bus = carrega(primeira)
    enqueue_alert(primeira, lst, ana, reason="new", search=bus)
    primeira.flush()  # holds the SQLite write lock, without commit

    erros: list[BaseException] = []

    def segunda():
        try:
            with sf() as s:
                lst2, ana2, bus2 = carrega(s)
                enqueue_alert(s, lst2, ana2, reason="new", search=bus2)
                s.commit()
        except BaseException as exc:  # noqa: BLE001 - the test wants the error
            erros.append(exc)

    t = threading.Thread(target=segunda)
    t.start()
    time.sleep(0.5)  # the second session already read "missing" and waits on SQLite
    primeira.commit()
    primeira.close()
    t.join(timeout=10)

    assert erros == []
    with sf() as s:
        assert s.query(Notification).count() == 1


# ------------------------------------------------------------ watchdog -----


def test_watchdog_encerra_quando_o_laco_de_ia_para_de_bater(sf, cfg):
    worker = _worker(sf, cfg)
    laco = LacoIA(worker)
    exits = []
    dog = Watchdog(worker, exit_fn=lambda: exits.append(1), outros=[laco])

    worker.last_loop_at = utcnow()
    laco.last_beat_at = utcnow()
    dog.check()
    assert exits == []

    # the Wallapop loop keeps beating; only the AI is stuck
    laco.last_beat_at = utcnow() - timedelta(seconds=601)
    dog.check()
    assert exits == [1]


def test_health_fica_nao_saudavel_com_o_laco_de_ia_parado(web):
    client, app = web
    app.state.worker = SimpleNamespace(last_loop_at=utcnow(), is_alive=lambda: True)
    app.state.laco_ia = SimpleNamespace(
        name="ia", last_beat_at=utcnow() - timedelta(seconds=601), is_alive=lambda: True
    )

    data = client.get("/health").json()

    assert data["ok"] is False
    assert data["seconds_since_last_loop"] >= 600
    assert data["laco_mais_atrasado"] == "ia"


# ------------------------------------------------ neither waits on the other ---


def test_coleta_roda_com_a_ia_presa_numa_chamada(sf, cfg, monkeypatch):
    """A stuck AI call (90 s, Gemini 503) does not hold the sweep."""
    presa = threading.Event()
    solta = threading.Event()

    def ia_presa(*_a, **_kw):
        presa.set()
        # far longer than the collection deadline: waiting on the AI would fail
        solta.wait(30)
        return 0

    monkeypatch.setattr(worker_mod, "process_pending", ia_presa)
    with sf() as s:
        make_search(s, baseline_done=True)
        s.commit()
    client = FakeWallapopClient(pages=[[item("a1")]])
    worker = _worker(sf, cfg, client=client, ia_separada=True)
    laco = _laco(worker)
    laco.start()
    try:
        assert presa.wait(ESPERA_S), "a IA nem comecou"
        coleta = threading.Thread(target=worker.volta)
        coleta.start()
        coleta.join(timeout=ESPERA_S)
        assert not coleta.is_alive(), "a coleta ficou esperando a IA"
        assert client.search_calls, "nenhuma varredura rodou"
    finally:
        solta.set()
        worker.stop_event.set()
        laco.join(timeout=ESPERA_S)


def test_ia_anda_com_a_varredura_presa_no_wallapop(sf, cfg, monkeypatch):
    """A long sweep (the morning full sweep) does not hold the AI queue."""
    rodou_ia = threading.Event()
    monkeypatch.setattr(worker_mod, "process_pending", lambda *_a, **_kw: rodou_ia.set() or 0)
    solta = threading.Event()

    class _ClientePreso(FakeWallapopClient):
        def search_page(self, params, next_page=None):
            # far longer than the AI deadline: waiting on the sweep would fail
            solta.wait(30)
            return super().search_page(params, next_page)

    with sf() as s:
        make_search(s, baseline_done=True)
        s.commit()
    worker = _worker(sf, cfg, client=_ClientePreso(pages=[[]]), ia_separada=True)
    coleta = threading.Thread(target=worker.volta)
    coleta.start()
    laco = _laco(worker)
    laco.start()
    try:
        assert rodou_ia.wait(ESPERA_S), "a IA esperou a varredura"
    finally:
        solta.set()
        worker.stop_event.set()
        coleta.join(timeout=ESPERA_S)
        laco.join(timeout=ESPERA_S)


def test_volta_do_wallapop_nao_chama_a_ia_quando_separada(sf, cfg, monkeypatch):
    chamadas = []
    monkeypatch.setattr(
        worker_mod, "process_pending", lambda *_a, **_kw: chamadas.append("ia") or 0
    )
    monkeypatch.setattr(
        worker_mod, "repontuar_pendentes", lambda *_a, **_kw: chamadas.append("repontuar") or 0
    )
    worker = _worker(sf, cfg, ia_separada=True)

    worker.volta()

    assert chamadas == []
    # and the AI is woken to look at what the sweep just enqueued
    assert worker.acordar_ia.is_set()


def test_loop_once_continua_rodando_tudo(sf, cfg, monkeypatch):
    """`loop_once` is still the full pass (tests and scripts)."""
    chamadas = []
    monkeypatch.setattr(
        worker_mod, "process_pending", lambda *_a, **_kw: chamadas.append("ia") or 0
    )
    worker = _worker(sf, cfg, ia_separada=True)

    worker.loop_once()

    assert chamadas == ["ia"]


def test_laco_de_ia_sai_com_o_stop_event(sf, cfg, monkeypatch):
    monkeypatch.setattr(worker_mod, "process_pending", lambda *_a, **_kw: 0)
    worker = _worker(sf, cfg, ia_separada=True)
    laco = _laco(worker)
    laco.start()
    worker.stop_event.set()
    laco.join(timeout=ESPERA_S)
    assert not laco.is_alive()
    assert laco.last_beat_at is not None


def test_laco_de_ia_sobrevive_a_um_erro(sf, cfg, monkeypatch):
    """An exception in one pass (e.g. `database is locked`) does not kill the thread."""
    voltas = []

    def explode(*_a, **_kw):
        voltas.append(1)
        if len(voltas) == 1:
            raise RuntimeError("database is locked")
        return 0

    monkeypatch.setattr(worker_mod, "process_pending", explode)
    worker = _worker(sf, cfg, ia_separada=True)
    laco = _laco(worker)
    laco.start()
    try:
        deadline = time.monotonic() + ESPERA_S
        while len(voltas) < 2 and time.monotonic() < deadline:
            time.sleep(0.01)
        assert len(voltas) >= 2
    finally:
        worker.stop_event.set()
        laco.join(timeout=ESPERA_S)


# ------------------------------------------------------- batch window ----


def _lote_incompleto(sf, *, idade_s=0.0):
    """One ready analysis, far from filling a batch."""
    with sf() as s:
        # A full sweep due now would mark the listing as gone and empty the queue.
        search = make_search(s, baseline_done=True, full_sweep_done_at=utcnow())
        listing = make_listing(s, search, detail_fetched=True)
        criada = utcnow() - timedelta(seconds=idade_s)
        s.add(Analysis(listing_id=listing.id, trigger="new", status="pending", created_at=criada))
        s.commit()


def _anota_o_despertar(worker):
    """Record, at each wake-up of the AI, whether the batch could already close."""
    prontos: list[bool] = []
    acorda = worker.acordar_ia.set

    def anota():
        prontos.append(worker._lote_pronto(25.0))
        acorda()

    worker.acordar_ia.set = anota
    return prontos


def test_lote_incompleto_espera_a_coleta_e_fecha_quando_ela_acaba(sf, cfg):
    durante: list[bool] = []

    class _Cliente(FakeWallapopClient):
        def search_page(self, params, next_page=None):
            durante.append(worker._lote_pronto(25.0))
            return super().search_page(params, next_page)

    _lote_incompleto(sf)
    worker = _worker(sf, cfg, client=_Cliente(pages=[[]]), ia_separada=True)
    despertares = _anota_o_despertar(worker)

    worker.volta()

    assert durante and not any(durante)
    assert despertares == [True]
    with sf() as s:
        assert len(s.execute(fila_pendente()).all()) == 1


def test_janela_ainda_vence_numa_coleta_longa(sf, cfg):
    durante: list[bool] = []

    class _Cliente(FakeWallapopClient):
        def search_page(self, params, next_page=None):
            durante.append(worker._lote_pronto(25.0))
            return super().search_page(params, next_page)

    _lote_incompleto(sf, idade_s=30)
    worker = _worker(sf, cfg, client=_Cliente(pages=[[]]), ia_separada=True)

    worker.volta()

    assert durante and all(durante)


def test_bloqueio_na_fila_de_vendedores_fecha_o_lote_e_acorda_a_ia(sf, cfg, monkeypatch):
    def bloqueia(*_a, **_kw):
        raise WallapopBlocked("HTTP 429")

    monkeypatch.setattr(worker_mod, "processar_fila_vendedores", bloqueia)
    _lote_incompleto(sf)
    worker = _worker(sf, cfg, ia_separada=True)
    despertares = _anota_o_despertar(worker)

    worker.volta()

    assert despertares == [True]
    assert worker.acordar_ia.is_set()


def test_erro_na_coleta_fecha_o_lote_e_acorda_a_ia(sf, cfg, monkeypatch):
    def explode():
        raise RuntimeError("database is locked")

    _lote_incompleto(sf)
    worker = _worker(sf, cfg, ia_separada=True)
    monkeypatch.setattr(worker, "_run_sweeps", explode)
    despertares = _anota_o_despertar(worker)

    with pytest.raises(RuntimeError):
        worker.volta()

    assert despertares == [True]
    assert worker.acordar_ia.is_set()


def test_coleta_pausada_nao_segura_o_lote(sf, cfg):
    _lote_incompleto(sf)
    with sf() as s:
        ate = utcnow() + timedelta(hours=1)
        set_setting(s, limites.CHAVE_PAUSA_ATE, ate.isoformat())
        s.commit()
    client = FakeWallapopClient(pages=[[]])
    worker = _worker(sf, cfg, client=client, ia_separada=True)

    worker.volta()

    assert client.search_calls == []
    assert worker._lote_pronto(25.0) is True


# ------------------------------------------------ seller between searches ----


def test_vendedor_que_vence_no_meio_da_varredura_sai_antes_da_proxima_busca(sf, cfg):
    """With the AI out of the loop, the seller wait is one search long.

    The alert enters `waiting_seller` while the first search sweeps; the seller
    lookup must go out before the second search's page, not on the next pass.
    """
    ordem: list[str] = []
    with sf() as s:
        primeira = make_search(s, name="a")
        make_search(s, name="b")
        dono = make_listing(s, seller_id="vend1", discarded=True)
        s.commit()
        dono_id, busca_id = dono.id, primeira.id

    class _Cliente(FakeWallapopClient):
        def search_page(self, params, next_page=None):
            ordem.append("pagina")
            if ordem.count("pagina") == 1:
                agora = utcnow()
                with sf() as s:
                    s.add(
                        Notification(
                            listing_id=dono_id,
                            search_id=busca_id,
                            chat_id="-1",
                            reason="new",
                            text="alerta",
                            status="waiting_seller",
                            seller_next_attempt_at=agora - timedelta(seconds=1),
                            seller_deadline_at=agora + timedelta(seconds=120),
                        )
                    )
                    s.commit()
            return super().search_page(params, next_page)

        def user_profile(self, user_id):
            ordem.append("vendedor")
            return super().user_profile(user_id)

    worker = _worker(sf, cfg, client=_Cliente(pages=[[]]), ia_separada=True)
    worker.volta()

    assert ordem[:3] == ["pagina", "vendedor", "pagina"], ordem


# ---------------------------------------------------------------- SQLite ---


def test_busy_timeout_de_15_segundos(cfg):
    engine = make_engine(cfg.db_path)
    try:
        with engine.connect() as conn:
            assert conn.execute(text("PRAGMA busy_timeout")).scalar() == 15000
    finally:
        engine.dispose()


def test_laco_de_ia_espera_a_primeira_leitura_da_config(sf, cfg, monkeypatch):
    """The first AI pass uses the database config, never the `.env` one."""
    rodou = threading.Event()
    monkeypatch.setattr(worker_mod, "process_pending", lambda *_a, **_kw: rodou.set() or 0)
    worker = _worker(sf, cfg, ia_separada=True)
    laco = LacoIA(worker, stop_event=worker.stop_event, intervalo_s=0.01)
    laco.start()
    try:
        assert not rodou.wait(0.3), "a IA rodou antes da config do banco"
        worker.volta()
        assert rodou.wait(ESPERA_S)
    finally:
        worker.stop_event.set()
        laco.join(timeout=ESPERA_S)


def test_irma_ja_avisou_com_reserva_concorrente_nao_deixa_linha_provisoria(sf):
    """The sibling check (local vs national search) comes before the reservation.

    While the first session re-alerts the national search (holding the write
    lock), the second tries to alert the local one for the same listing. The
    sibling already alerted, so it returns early. Reserving first would wait on
    the lock, write a provisional row (`status="filtered"`) and leave it behind.
    """
    from tests.test_alerta_irmas import _avisa, _familia

    with sf() as s:
        nacional, local, anuncio, analise = _familia(s)
        _avisa(s, anuncio, analise, nacional)
        s.commit()
        ids = (anuncio.id, analise.id, nacional.id, local.id)

    def carrega(s, busca_id):
        return (s.get(Listing, ids[0]), s.get(Analysis, ids[1]), s.get(Search, busca_id))

    aquece = [sf(), sf()]
    for sessao in aquece:
        sessao.execute(text("SELECT 1"))
    for sessao in aquece:
        sessao.close()

    primeira = sf()
    lst, ana, bus = carrega(primeira, ids[2])
    enqueue_alert(primeira, lst, ana, reason="price_drop", search=bus, realert=True)
    primeira.flush()  # the re-alerted national search holds the write lock

    erros: list[BaseException] = []

    def segunda():
        try:
            with sf() as s:
                lst2, ana2, bus2 = carrega(s, ids[3])
                enqueue_alert(s, lst2, ana2, reason="new", search=bus2)
                s.commit()
        except BaseException as exc:  # noqa: BLE001 - the test wants the error
            erros.append(exc)

    t = threading.Thread(target=segunda)
    t.start()
    time.sleep(0.5)
    primeira.commit()
    primeira.close()
    t.join(timeout=10)

    assert erros == []
    with sf() as s:
        linhas = s.query(Notification).all()
        assert [n.search_id for n in linhas] == [ids[2]]
        assert all(n.status != "filtered" for n in linhas)
