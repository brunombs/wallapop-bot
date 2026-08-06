from datetime import datetime, timedelta

from app.db import MADRID, now_madrid, utcnow
from app.models import Analysis, Notification, Search
from app.settings_store import set_setting
from app.worker import Worker, full_sweep_due, incremental_due, run_backup
from tests.factories import make_listing, make_search
from tests.fakes import FakePool, FakeWallapopClient, item


def _search(**kw):
    defaults = dict(name="s", url="u", api_params="{}", chat_id="-1",
                    baseline_done=True, interval_minutes=5)
    defaults.update(kw)
    return Search(**defaults)


def test_incremental_due():
    now = utcnow()
    assert incremental_due(_search(last_incremental_at=None), now) is True
    recent = _search(last_incremental_at=now - timedelta(minutes=2))
    assert incremental_due(recent, now) is False
    old = _search(last_incremental_at=now - timedelta(minutes=6))
    assert incremental_due(old, now) is True
    assert incremental_due(_search(baseline_done=False), now) is False


def test_full_sweep_due():
    madrid_8h = datetime(2026, 7, 20, 8, 0, tzinfo=MADRID)
    madrid_6h = datetime(2026, 7, 20, 6, 0, tzinfo=MADRID)
    never = _search(last_full_sweep_at=None)
    assert full_sweep_due(never, madrid_8h, 7) is True
    assert full_sweep_due(never, madrid_6h, 7) is False
    done_today = _search(last_full_sweep_at=datetime(2026, 7, 20, 5, 30))
    assert full_sweep_due(done_today, madrid_8h, 7) is False
    done_yesterday = _search(last_full_sweep_at=datetime(2026, 7, 19, 5, 30))
    assert full_sweep_due(done_yesterday, madrid_8h, 7) is True


def test_run_backup_cria_e_poda(cfg, sf):
    from pathlib import Path
    for i in range(9):
        Path(cfg.backup_dir).mkdir(parents=True, exist_ok=True)
        (Path(cfg.backup_dir) / f"wallapop-2026-01-0{i}.db").write_text("x")
    dest = run_backup(cfg.db_path, cfg.backup_dir, keep=7)
    assert dest.exists()
    backups = sorted(Path(cfg.backup_dir).glob("wallapop-*.db"))
    assert len(backups) == 7


def _worker(sf, cfg, client=None, pool=None, **cfg_over):
    from dataclasses import replace
    fake_time = [1000.0]
    worker = Worker(sf, replace(cfg, full_sweep_hour=0, **cfg_over),
                    client=client or FakeWallapopClient(pages=[[]]),
                    pool=pool or FakePool([]),
                    clock=lambda: fake_time[0])
    return worker, fake_time


def test_loop_roda_baseline_e_incremental(sf, cfg):
    with sf() as s:
        make_search(s, baseline_done=False)
        s.commit()
    client = FakeWallapopClient(pages=[[item("a1")]])
    worker, _t = _worker(sf, cfg, client=client)
    worker.loop_once()
    with sf() as s:
        search = s.query(Search).one()
        assert search.baseline_done is True
    assert worker.last_loop_at is not None


def test_bloqueio_ativa_cooldown_e_alerta(sf, cfg):
    with sf() as s:
        set_setting(s, "error_chat_id", "-9")
        make_search(s)
        s.commit()
    client = FakeWallapopClient()
    client.raise_blocked = True
    worker, fake_time = _worker(sf, cfg, client=client, block_alert_minutes=0)
    worker.loop_once()
    assert worker.cooldown_until == 1000.0 + 300.0
    with sf() as s:  # alerta de bloqueio no grupo de erros
        assert s.query(Notification).filter_by(reason="ops").count() == 1
    calls_before = len(client.search_calls)
    worker.loop_once()  # ainda em cooldown: nao chama o wallapop
    assert len(client.search_calls) == calls_before
    # cooldown vence e o wallapop volta: mensagem de normalizacao
    fake_time[0] += 301.0
    client.raise_blocked = False
    client.pages = [[]]
    worker.loop_once()
    with sf() as s:
        ops = s.query(Notification).filter_by(reason="ops").all()
        assert len(ops) == 2
        assert "normalizadas" in ops[1].text


def test_backlog_alerta_uma_vez_por_dia(sf, cfg):
    from app.ai.providers import AllProvidersExhausted
    with sf() as s:
        set_setting(s, "error_chat_id", "-9")
        search = make_search(s)
        search.last_full_sweep_at = utcnow()
        for i in range(3):
            listing = make_listing(s, search)
            s.add(Analysis(listing_id=listing.id, trigger="new"))
        s.commit()
    pool = FakePool([AllProvidersExhausted("fim"), AllProvidersExhausted("fim")])
    worker, _t = _worker(sf, cfg, pool=pool, ai_backlog_alert=3)
    worker.loop_once()
    worker.loop_once()
    with sf() as s:
        assert s.query(Notification).filter_by(reason="ops").count() == 1


def test_backup_diario_uma_vez(sf, cfg):
    with sf() as s:
        s.commit()
    worker, _t = _worker(sf, cfg)
    worker.loop_once()
    worker.loop_once()
    from pathlib import Path
    assert len(list(Path(cfg.backup_dir).glob("wallapop-*.db"))) == 1


def test_pool_de_ia_reconstruido_so_quando_a_assinatura_muda(sf, cfg):
    from app.settings_store import set_settings
    construidos = []

    def _fabrica(cfg_efetiva, _sf):
        construidos.append(cfg_efetiva)
        return FakePool([])

    worker = Worker(sf, cfg, client=FakeWallapopClient(pages=[[]]),
                    pool=FakePool([]), pool_factory=_fabrica,
                    clock=lambda: 1000.0)
    inicial = worker.pool
    worker.loop_once()
    assert worker.pool is inicial and construidos == []  # banco vazio: nada muda
    with sf() as s:
        set_settings(s, {"gemini_api_key": "nova"})
    worker.loop_once()
    # a propriedade publica e o que rota e poller leem: precisa ver o pool novo
    assert worker.pool is not inicial
    assert worker.pool is worker._pool
    assert construidos[-1].gemini_api_key == "nova"
    novo = worker.pool
    worker.loop_once()
    assert worker.pool is novo  # assinatura estavel: nao reconstroi de novo


def test_config_efetiva_do_banco_vale_no_ciclo(sf, cfg):
    from app.settings_store import set_settings
    with sf() as s:
        set_settings(s, {"poda_payload_dias": "3"})
    worker, _t = _worker(sf, cfg, poda_payload_dias=7)
    worker.loop_once()
    assert worker.cfg_efetiva.poda_payload_dias == 3


def test_watchdog_stale():
    from datetime import timedelta
    from app.worker import watchdog_stale
    now = utcnow()
    assert watchdog_stale(None, now) is False
    assert watchdog_stale(now - timedelta(seconds=599), now) is False
    assert watchdog_stale(now - timedelta(seconds=600), now) is True


def test_watchdog_encerra_processo_quando_travado(sf, cfg):
    from datetime import timedelta
    from app.worker import Watchdog
    worker, _t = _worker(sf, cfg)
    exits = []
    dog = Watchdog(worker, exit_fn=lambda: exits.append(1))
    dog.check()
    assert exits == []  # nunca rodou: nao mata
    worker.last_loop_at = utcnow() - timedelta(seconds=601)
    dog.check()
    assert exits == [1]
    worker.last_loop_at = utcnow()
    dog.check()
    assert exits == [1]  # saudavel: nao mata de novo


def test_watchdog_cobre_travamento_antes_do_primeiro_loop(sf, cfg):
    from datetime import timedelta
    from app.worker import Watchdog
    worker, _t = _worker(sf, cfg)
    exits = []
    dog = Watchdog(worker, exit_fn=lambda: exits.append(1))
    dog.check()
    assert exits == []  # recem-criado: dentro da carencia
    dog._started_at = utcnow() - timedelta(seconds=601)
    dog.check()
    assert exits == [1]  # nunca completou 1 loop e passou da carencia: mata


def test_erro_generico_do_wallapop_nao_derruba_o_loop(sf, cfg):
    from app.wallapop.client import WallapopError

    class _ErroClient(FakeWallapopClient):
        def search_page(self, params, next_page=None):
            raise WallapopError("HTTP 500")

    with sf() as s:
        make_search(s)  # baseline_done=True e last_incremental_at=None: due
        s.commit()
    worker, _t = _worker(sf, cfg, client=_ErroClient())
    worker.loop_once()  # nao pode propagar
    assert worker.last_loop_at is not None


def test_heartbeat_durante_varreduras(sf, cfg):
    with sf() as s:
        make_search(s, baseline_done=False)
        make_search(s, baseline_done=False)
        s.commit()
    client = FakeWallapopClient(pages=[[]])
    worker, _t = _worker(sf, cfg, client=client)
    calls = []
    original = worker._heartbeat

    def _spy():
        calls.append(1)
        original()

    worker._heartbeat = _spy
    worker.loop_once()
    # inicio + 1 por busca no minimo (2 buscas) + apos IA: >= 4 no shape atual,
    # >= 3 mantem o teste robusto a pequenos ajustes de onde o heartbeat bate.
    assert len(calls) >= 3
