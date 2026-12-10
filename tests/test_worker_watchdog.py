"""Watchdog, heartbeat and slow step logging."""

import logging
from datetime import timedelta

from app import limites as limites_mod
from app.db import utcnow
from app.models import Analysis
from tests.factories import make_listing, make_search, make_worker
from tests.fakes import FakePool, FakeWallapopClient, detail, item


def test_watchdog_so_dispara_apos_10_minutos_sem_heartbeat():
    from datetime import timedelta

    from app.worker import watchdog_stale

    now = utcnow()
    assert watchdog_stale(None, now) is False
    assert watchdog_stale(now - timedelta(seconds=599), now) is False
    assert watchdog_stale(now - timedelta(seconds=600), now) is True


def test_watchdog_encerra_processo_quando_travado(sf, cfg):
    from datetime import timedelta

    from app.worker import Watchdog

    worker, _t = make_worker(sf, cfg)
    exits = []
    dog = Watchdog(worker, exit_fn=lambda: exits.append(1))
    dog.check()
    assert exits == []  # never ran: do not kill
    worker.last_loop_at = utcnow() - timedelta(seconds=601)
    dog.check()
    assert exits == [1]
    worker.last_loop_at = utcnow()
    dog.check()
    assert exits == [1]  # healthy: no second kill


def test_watchdog_nao_mata_ao_voltar_de_sleep(sf, cfg, monkeypatch):
    import app.worker as worker_mod

    relogio = [utcnow()]
    monkeypatch.setattr(worker_mod, "utcnow", lambda: relogio[0])
    worker, _t = make_worker(sf, cfg)
    worker.last_loop_at = relogio[0]
    exits = []
    dog = worker_mod.Watchdog(worker, exit_fn=lambda: exits.append(1), check_every_s=60.0)

    dog.check()
    relogio[0] += timedelta(seconds=601)  # the whole process was suspended
    dog.check()

    assert exits == []
    relogio[0] += timedelta(seconds=60)
    dog.check()
    assert exits == [1]


def test_watchdog_gap_exatamente_no_limite_nao_recebe_perdao(sf, cfg, monkeypatch):
    import app.worker as worker_mod

    relogio = [utcnow()]
    monkeypatch.setattr(worker_mod, "utcnow", lambda: relogio[0])
    worker, _t = make_worker(sf, cfg)
    worker.last_loop_at = relogio[0]
    exits = []
    dog = worker_mod.Watchdog(worker, exit_fn=lambda: exits.append(1), check_every_s=60.0)

    dog.check()
    relogio[0] += timedelta(seconds=180)
    worker.last_loop_at = relogio[0] - timedelta(seconds=600)
    dog.check()

    assert exits == [1]


def test_watchdog_ainda_mata_travamento_real_com_checks_regulares(sf, cfg, monkeypatch):
    import app.worker as worker_mod

    relogio = [utcnow()]
    monkeypatch.setattr(worker_mod, "utcnow", lambda: relogio[0])
    worker, _t = make_worker(sf, cfg)
    worker.last_loop_at = relogio[0]
    exits = []
    dog = worker_mod.Watchdog(worker, exit_fn=lambda: exits.append(1), check_every_s=60.0)

    dog.check()
    for _ in range(10):
        relogio[0] += timedelta(seconds=60)
        dog.check()

    assert exits == [1]


def test_watchdog_cobre_travamento_antes_do_primeiro_loop(sf, cfg):
    from datetime import timedelta

    from app.worker import Watchdog

    worker, _t = make_worker(sf, cfg)
    exits = []
    dog = Watchdog(worker, exit_fn=lambda: exits.append(1))
    dog.check()
    assert exits == []  # just created: within the grace period
    dog._started_at = utcnow() - timedelta(seconds=601)
    dog.check()
    assert exits == [1]  # no loop completed past the grace period: kill


def test_heartbeat_bate_entre_uma_varredura_e_outra(sf, cfg):
    with sf() as s:
        make_search(s, baseline_done=False)
        make_search(s, baseline_done=False)
        s.commit()
    client = FakeWallapopClient(pages=[[]])
    worker, _t = make_worker(sf, cfg, client=client)
    calls = []
    original = worker._heartbeat

    def _spy():
        calls.append(1)
        original()

    worker._heartbeat = _spy
    worker.loop_once()
    # at least start, one per search and one after the LLM step
    assert len(calls) >= 3


def test_watchdog_nao_mata_busca_que_progride_entre_detalhes(sf, cfg, monkeypatch):
    """Each slow detail must beat the heartbeat, though two exceed 600 s together."""
    import app.worker as worker_mod

    relogio = [utcnow()]
    monkeypatch.setattr(worker_mod, "utcnow", lambda: relogio[0])

    with sf() as s:
        make_search(s, interval_minutes=0, full_sweep_done_at=relogio[0])
        s.commit()

    exits = []
    dog = None

    class _DetalhesLentos(FakeWallapopClient):
        def item_detail(self, item_id):
            for _ in range(5):
                relogio[0] += timedelta(seconds=60)
                dog.check()
            relogio[0] += timedelta(seconds=1)
            dog.check()
            return super().item_detail(item_id)

    client = _DetalhesLentos(
        pages=[[item("n1"), item("n2")]],
        details={"n1": detail("n1"), "n2": detail("n2")},
    )
    worker, _t = make_worker(sf, cfg, client=client)
    dog = worker_mod.Watchdog(worker, exit_fn=lambda: exits.append(1))

    worker.loop_once()

    assert client.detail_calls == ["n1", "n2"]
    assert exits == []


def test_watchdog_nao_mata_fila_ia_que_progride_entre_anuncios(sf, cfg, monkeypatch):
    """`process_pending` must beat the heartbeat between slow listings."""
    import app.ai.extract as extract_mod
    import app.worker as worker_mod

    relogio = [utcnow()]
    monkeypatch.setattr(worker_mod, "utcnow", lambda: relogio[0])

    with sf() as s:
        search = make_search(s)
        ids = []
        for _ in range(2):
            listing = make_listing(s, search, detail_fetched=True)
            s.add(
                Analysis(
                    listing_id=listing.id,
                    trigger="new",
                    price_at=listing.price,
                    profile_key="iphone",
                )
            )
            ids.append(listing.id)
        s.commit()

    pool = FakePool(
        [
            [
                {
                    "id": listing_id,
                    "is_target": True,
                    "confidence": 0.9,
                    "model": "iphone 13 pro",
                    "storage": 128,
                }
                for listing_id in ids
            ]
        ]
    )
    worker, _t = make_worker(sf, cfg, pool=pool)
    exits = []
    dog = worker_mod.Watchdog(worker, exit_fn=lambda: exits.append(1))
    aplicar_real = extract_mod._apply_extraction

    def _aplicar_lento(*args, **kwargs):
        for _ in range(5):
            relogio[0] += timedelta(seconds=60)
            dog.check()
        relogio[0] += timedelta(seconds=1)
        dog.check()
        return aplicar_real(*args, **kwargs)

    monkeypatch.setattr(extract_mod, "_apply_extraction", _aplicar_lento)
    monkeypatch.setattr(worker, "_run_sweeps", lambda: None)

    worker.loop_once()

    assert exits == []


def test_watchdog_nao_mata_repontuacao_que_progride_entre_analises(sf, cfg, monkeypatch):
    """Rescoring must beat the heartbeat between slow analyses."""
    import json

    import app.ai.analyze as analyze_mod
    import app.worker as worker_mod

    relogio = [utcnow()]
    monkeypatch.setattr(worker_mod, "utcnow", lambda: relogio[0])

    with sf() as s:
        search = make_search(s, profile_key="iphone")
        for _ in range(2):
            listing = make_listing(s, search)
            s.add(
                Analysis(
                    listing_id=listing.id,
                    trigger="new",
                    status="done",
                    profile_key="iphone",
                    is_product=True,
                    ref_kind="none",
                    extracted=json.dumps(
                        {
                            "is_target": True,
                            "confidence": 1.0,
                            "model": "iphone 13 pro",
                            "storage_gb": 128,
                        }
                    ),
                )
            )
        s.commit()

    worker, _t = make_worker(sf, cfg)
    exits = []
    dog = worker_mod.Watchdog(worker, exit_fn=lambda: exits.append(1))
    pontuadas = []

    def _pontuar_lento(session, config, listing, analysis):
        for _ in range(5):
            relogio[0] += timedelta(seconds=60)
            dog.check()
        relogio[0] += timedelta(seconds=1)
        dog.check()
        pontuadas.append(analysis.id)

    monkeypatch.setattr(analyze_mod, "rescore", _pontuar_lento)
    monkeypatch.setattr(worker, "_run_sweeps", lambda: None)

    worker.loop_once()

    assert len(pontuadas) == 2
    assert exits == []


def test_watchdog_grava_a_pilha_das_threads_antes_de_encerrar(sf, cfg, capfd):
    """The watchdog dumps thread stacks so the log shows where it hung."""
    from app.worker import Watchdog

    worker, _t = make_worker(sf, cfg)
    worker.last_loop_at = utcnow() - timedelta(seconds=601)
    exits = []
    dog = Watchdog(worker, exit_fn=lambda: exits.append(1))

    dog.check()

    assert exits == [1]
    assert "most recent call first" in capfd.readouterr().err


def test_etapa_lenta_do_ciclo_aparece_no_log(sf, cfg, caplog, monkeypatch):
    worker, fake_time = make_worker(sf, cfg)

    def _repontuar_lento():
        fake_time[0] += 45.0

    monkeypatch.setattr(worker, "_repontuar", _repontuar_lento)
    monkeypatch.setattr(worker, "_run_sweeps", lambda: None)

    with caplog.at_level(logging.INFO, logger="app.worker"):
        worker.loop_once()

    lentas = [r for r in caplog.records if "etapa lenta" in r.getMessage()]
    assert len(lentas) == 1
    assert "repontuacao" in lentas[0].getMessage()
    assert "45" in lentas[0].getMessage()


def test_ciclo_rapido_nao_gera_log_de_etapa(sf, cfg, caplog, monkeypatch):
    worker, _t = make_worker(sf, cfg)
    monkeypatch.setattr(worker, "_run_sweeps", lambda: None)

    with caplog.at_level(logging.INFO, logger="app.worker"):
        worker.loop_once()

    assert not [r for r in caplog.records if "etapa lenta" in r.getMessage()]


def _gate_no_relogio(fake_time):
    """Fixed 3 s queue that sleeps on the worker's fake clock."""

    def _dorme(segundos):
        fake_time[0] += segundos

    return limites_mod.RequestGate(
        3.0, 3.0, clock=lambda: fake_time[0], sleep=_dorme, ruido=lambda a, _b: a
    )


def test_pausas_da_fila_nao_contam_como_etapa_lenta(sf, cfg, caplog, monkeypatch):
    """Anti-ban pauses do not count toward "slow step"."""
    worker, fake_time = make_worker(sf, cfg, gate_de=_gate_no_relogio)

    def _varredura_com_pausas():
        for _ in range(15):
            worker._gate.wait()
            fake_time[0] += 0.5

    monkeypatch.setattr(worker, "_run_sweeps", _varredura_com_pausas)

    with caplog.at_level(logging.INFO, logger="app.worker"):
        worker.loop_once()

    assert not [r for r in caplog.records if "etapa lenta" in r.getMessage()]


def test_trabalho_lento_entre_pausas_ainda_aparece_no_log(sf, cfg, caplog, monkeypatch):
    """Real slow work still gets logged, with the pause time shown."""
    worker, fake_time = make_worker(sf, cfg, gate_de=_gate_no_relogio)

    def _varredura_lenta():
        for _ in range(4):
            worker._gate.wait()
            fake_time[0] += 0.5
        fake_time[0] += 35.0

    monkeypatch.setattr(worker, "_run_sweeps", _varredura_lenta)

    with caplog.at_level(logging.INFO, logger="app.worker"):
        worker.loop_once()

    lentas = [r for r in caplog.records if "etapa lenta" in r.getMessage()]
    assert len(lentas) == 1
    assert lentas[0].levelno == logging.INFO
    assert "varreduras levou 44.5 s" in lentas[0].getMessage()
    assert "7.5 s de pausa da fila" in lentas[0].getMessage()
