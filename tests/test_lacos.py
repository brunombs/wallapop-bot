"""Onda 9: o laco do Wallapop e o laco de IA andam sem esperar um pelo outro.

Cada teste reproduz um defeito que so existe com duas threads: contador que
perde soma, intervalo do modelo violado, alerta duplicado que derruba o lote,
watchdog cego para um laco parado e coleta presa atras da IA (ou o contrario).
"""
from __future__ import annotations

import threading
import time
from dataclasses import replace
from datetime import timedelta
from types import SimpleNamespace

from sqlalchemy import text

import app.worker as worker_mod
from app.ai.providers import ProviderPool
from app.db import make_engine, utcnow
from app.models import Analysis, Listing, Notification, ProviderState, Search
from app.telegram import enqueue_alert
from app.worker import LacoIA, Watchdog, Worker
from tests.factories import make_listing, make_search
from tests.fakes import FakePool, FakeWallapopClient, item

ESPERA_S = 5.0


def _worker(sf, cfg, client=None, **kw):
    return Worker(sf, replace(cfg, full_sweep_hour=0),
                  client=client or FakeWallapopClient(pages=[[]]),
                  pool=FakePool([]), **kw)


def _laco(worker):
    """O laco de IA ja liberado, como depois da primeira volta do worker."""
    worker.config_pronta.set()
    return LacoIA(worker, stop_event=worker.stop_event, intervalo_s=0.01)


# ----------------------------------------------------------- cota da IA ----

class _HttpQueAnota:
    """Responde sempre o mesmo JSON e anota QUANDO cada chamada saiu."""

    def __init__(self):
        self.inicios: list[float] = []
        self._lock = threading.Lock()

    def post(self, url, json=None, headers=None, timeout=None):
        with self._lock:
            self.inicios.append(time.monotonic())
        return SimpleNamespace(
            status_code=200, headers={}, text="",
            json=lambda: {"candidates": [
                {"content": {"parts": [{"text": '{"ok": 1}'}]}}]})


def test_duas_threads_no_mesmo_modelo_respeitam_o_intervalo_e_somam_a_cota(
        sf, cfg):
    """Sem trava, as duas threads leem `_last_call` juntas e saem juntas.

    E o caso real da onda 9: a fila de IA e o juiz da queda de preco (que roda
    dentro da varredura) chamando o mesmo modelo ao mesmo tempo. Alem do
    intervalo, a conta da cota (`ProviderState.used`, ler-somar-gravar) nao
    pode perder chamada.
    """
    http = _HttpQueAnota()
    pool = ProviderPool(
        replace(cfg, gemini_api_key="gk", gemini_analyze_models="g:100:0.3",
                gemini_confirm_models=""), sf, http=http)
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
    intervalos = [b - a for a, b in zip(inicios, inicios[1:])]
    assert min(intervalos) >= 0.28, intervalos
    with sf() as s:
        assert s.get(ProviderState, "g").used == 4


# --------------------------------------------------- fila do Telegram ------

def test_mesmo_par_enfileirado_por_duas_sessoes_nao_derruba_a_segunda(sf):
    """IA e queda de preco enfileirando o mesmo (anuncio, busca) juntas.

    A segunda sessao nao viu a linha da primeira (ainda sem commit), tentou um
    INSERT cego e estourava o indice unico: o rollback levava junto o resto do
    lote do `_resolver`. O upsert tem de esperar a primeira e reaproveitar a
    linha dela.
    """
    with sf() as s:
        search = make_search(s)
        listing = make_listing(s, search)
        analysis = Analysis(listing_id=listing.id, trigger="new",
                            status="done", score=90)
        s.add(analysis)
        s.commit()
        ids = (listing.id, search.id, analysis.id)

    def carrega(s):
        return (s.get(Listing, ids[0]), s.get(Analysis, ids[2]),
                s.get(type(search), ids[1]))

    # Duas conexoes ja abertas no pool, como em producao. Conexao NOVA roda
    # os PRAGMAs de abertura (`app.db._pragmas`), e eles esperam a trava de
    # escrita: a segunda sessao ficaria parada ali, e nao no ponto da corrida.
    aquece = [sf(), sf()]
    for sessao in aquece:
        sessao.execute(text("SELECT 1"))
    for sessao in aquece:
        sessao.close()

    primeira = sf()
    lst, ana, bus = carrega(primeira)
    enqueue_alert(primeira, lst, ana, reason="new", search=bus)
    primeira.flush()  # segura a trava de escrita do SQLite, sem commit

    erros: list[BaseException] = []

    def segunda():
        try:
            with sf() as s:
                lst2, ana2, bus2 = carrega(s)
                enqueue_alert(s, lst2, ana2, reason="new", search=bus2)
                s.commit()
        except BaseException as exc:  # noqa: BLE001 - o teste quer o erro
            erros.append(exc)

    t = threading.Thread(target=segunda)
    t.start()
    time.sleep(0.5)  # a segunda ja leu "nao existe" e esta na fila do SQLite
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

    # o laco do Wallapop segue batendo; so a IA travou
    laco.last_beat_at = utcnow() - timedelta(seconds=601)
    dog.check()
    assert exits == [1]


def test_health_fica_nao_saudavel_com_o_laco_de_ia_parado(web):
    client, app = web
    app.state.worker = SimpleNamespace(last_loop_at=utcnow(),
                                       is_alive=lambda: True)
    app.state.laco_ia = SimpleNamespace(
        name="ia", last_beat_at=utcnow() - timedelta(seconds=601),
        is_alive=lambda: True)

    data = client.get("/health").json()

    assert data["ok"] is False
    assert data["seconds_since_last_loop"] >= 600
    assert data["laco_mais_atrasado"] == "ia"


# ------------------------------------------------- um nao espera o outro ---

def test_coleta_roda_com_a_ia_presa_numa_chamada(sf, cfg, monkeypatch):
    """A IA presa (chamada de 90 s, Gemini com 503) nao segura a varredura."""
    presa = threading.Event()
    solta = threading.Event()

    def ia_presa(*_a, **_kw):
        presa.set()
        # bem mais que o prazo da coleta: quem espera a IA nao termina a tempo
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
    """Uma varredura longa (completa da manha) nao segura a fila de IA."""
    rodou_ia = threading.Event()
    monkeypatch.setattr(worker_mod, "process_pending",
                        lambda *_a, **_kw: rodou_ia.set() or 0)
    solta = threading.Event()

    class _ClientePreso(FakeWallapopClient):
        def search_page(self, params, next_page=None):
            # bem mais que o prazo da IA: se ela esperasse a coleta, falharia
            solta.wait(30)
            return super().search_page(params, next_page)

    with sf() as s:
        make_search(s, baseline_done=True)
        s.commit()
    worker = _worker(sf, cfg, client=_ClientePreso(pages=[[]]),
                     ia_separada=True)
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


def test_volta_do_wallapop_nao_chama_a_ia_quando_separada(sf, cfg,
                                                          monkeypatch):
    chamadas = []
    monkeypatch.setattr(worker_mod, "process_pending",
                        lambda *_a, **_kw: chamadas.append("ia") or 0)
    monkeypatch.setattr(worker_mod, "repontuar_pendentes",
                        lambda *_a, **_kw: chamadas.append("repontuar") or 0)
    worker = _worker(sf, cfg, ia_separada=True)

    worker.volta()

    assert chamadas == []
    # e a IA e acordada para olhar o que a varredura acabou de enfileirar
    assert worker.acordar_ia.is_set()


def test_loop_once_continua_rodando_tudo(sf, cfg, monkeypatch):
    """`loop_once` e a volta inteira (testes e scripts), separada ou nao."""
    chamadas = []
    monkeypatch.setattr(worker_mod, "process_pending",
                        lambda *_a, **_kw: chamadas.append("ia") or 0)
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
    """Excecao numa volta (ex.: `database is locked`) nao mata a thread."""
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


# --------------------------------------------- vendedor entre as buscas ----

def test_vendedor_que_vence_no_meio_da_varredura_sai_antes_da_proxima_busca(
        sf, cfg):
    """Sem a IA no laco, a espera do vendedor vira o tempo de UMA busca.

    O alerta entra em `waiting_seller` enquanto a primeira busca varre; a
    consulta do vendedor tem de sair antes da pagina da segunda busca, e nao
    so na proxima volta do laco.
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
                    s.add(Notification(
                        listing_id=dono_id, search_id=busca_id,
                        chat_id="-1", reason="new",
                        text="alerta", status="waiting_seller",
                        seller_next_attempt_at=agora - timedelta(seconds=1),
                        seller_deadline_at=agora + timedelta(seconds=120)))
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
    """A primeira volta da IA usa a config do banco, nunca a do `.env`."""
    rodou = threading.Event()
    monkeypatch.setattr(worker_mod, "process_pending",
                        lambda *_a, **_kw: rodou.set() or 0)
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
    """A checagem da irma (busca local x nacional) vem ANTES da reserva.

    Enquanto a primeira sessao realerta a nacional (segurando a trava de
    escrita), a segunda tenta avisar a local do mesmo anuncio. A irma ja
    avisou, entao a segunda sai cedo. Com a reserva antes da checagem, ela
    esperaria a trava, gravaria a linha provisoria (`status="filtered"`, texto
    pela metade) e sairia, deixando-a no banco.
    """
    from tests.test_alerta_irmas import _avisa, _familia

    with sf() as s:
        nacional, local, anuncio, analise = _familia(s)
        _avisa(s, anuncio, analise, nacional)
        s.commit()
        ids = (anuncio.id, analise.id, nacional.id, local.id)

    def carrega(s, busca_id):
        return (s.get(Listing, ids[0]), s.get(Analysis, ids[1]),
                s.get(Search, busca_id))

    aquece = [sf(), sf()]
    for sessao in aquece:
        sessao.execute(text("SELECT 1"))
    for sessao in aquece:
        sessao.close()

    primeira = sf()
    lst, ana, bus = carrega(primeira, ids[2])
    enqueue_alert(primeira, lst, ana, reason="price_drop", search=bus,
                  realert=True)
    primeira.flush()  # a nacional realertada segura a trava de escrita

    erros: list[BaseException] = []

    def segunda():
        try:
            with sf() as s:
                lst2, ana2, bus2 = carrega(s, ids[3])
                enqueue_alert(s, lst2, ana2, reason="new", search=bus2)
                s.commit()
        except BaseException as exc:  # noqa: BLE001 - o teste quer o erro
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
