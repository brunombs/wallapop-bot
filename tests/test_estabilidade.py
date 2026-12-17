"""Stability regressions: backup time, sweep spreading and the watchdog."""

from __future__ import annotations

from datetime import datetime, timedelta

import pytest

import app.worker as worker_mod
from app.db import utcnow
from app.models import Notification, Search
from app.telegram import RETRY_AFTER_MAX_S, TelegramSender
from app.worker import Watchdog, Worker, full_sweep_due
from tests.fakes import FakePool, FakeWallapopClient
from tests.test_telegram import _R, FakeHttp, _sender_setup


@pytest.mark.parametrize("hora,minuto,esperado", [(3, 59, 0), (4, 30, 1)])
def test_backup_diario_so_sai_depois_das_quatro(sf, cfg, monkeypatch, hora, minuto, esperado):
    feitos = []
    monkeypatch.setattr(worker_mod, "now_madrid", lambda: datetime(2026, 12, 10, hora, minuto))
    monkeypatch.setattr(worker_mod, "run_backup", lambda *a, **k: feitos.append(a))
    worker = Worker(sf, cfg, client=FakeWallapopClient(pages=[[]]), pool=FakePool([]))
    worker._maybe_backup()
    assert len(feitos) == esperado


def _busca(**kw):
    return Search(name="s", url="u", api_params="{}", chat_id="-1", baseline_done=True, **kw)


def test_varreduras_completas_sao_espalhadas_por_horas_diferentes():
    def devida(busca_id, hora, base=7):
        return full_sweep_due(_busca(id=busca_id), datetime(2026, 12, 10, hora, 0), base)

    assert devida(15, 4) and not devida(15, 3)  # 15 % 6 = 3
    assert devida(12, 7) and not devida(12, 6)  # 12 % 6 = 0
    assert devida(17, 2) and not devida(17, 1)  # 17 % 6 = 5
    # hour 0 still applies to all
    assert all(devida(i, 0, base=0) for i in range(1, 8))


def test_watchdog_encerra_se_o_remetente_para_de_bater(sf, cfg):
    worker = Worker(sf, cfg, client=FakeWallapopClient(pages=[[]]), pool=FakePool([]))
    sender = TelegramSender(sf, http=FakeHttp([]), sleep=lambda _s: None)
    saidas = []
    dog = Watchdog(worker, exit_fn=lambda: saidas.append(1), outros=[sender])
    worker.last_loop_at = utcnow()
    sender.step()
    assert sender.last_beat_at is not None
    dog.check()
    assert saidas == []
    sender.last_beat_at = utcnow() - timedelta(seconds=601)
    dog.check()
    assert saidas == [1]


def test_retry_after_enorme_e_limitado_abaixo_do_watchdog(sf):
    _sender_setup(sf, photo=False)
    http = FakeHttp([_R({"ok": False, "parameters": {"retry_after": 3600}})])
    sonos = []
    sender = TelegramSender(sf, http=http, sleep=sonos.append)
    sender.step()
    assert sonos == [float(RETRY_AFTER_MAX_S)]
    assert RETRY_AFTER_MAX_S < worker_mod.WATCHDOG_STALE_S
    with sf() as s:
        assert s.query(Notification).one().status == "pending"


def test_app_entrega_o_remetente_do_telegram_ao_watchdog(cfg, monkeypatch):
    from fastapi.testclient import TestClient

    from app.api.main import create_app

    vigiados = []

    class _Parada:
        def __init__(self, *a, **kw):
            self.name = "parada"
            vigiados.extend(kw.get("outros", ()))

        def start(self):
            pass

        def join(self, timeout=None):
            pass

    for nome in ("Worker", "LacoIA", "Watchdog"):
        monkeypatch.setattr(worker_mod, nome, _Parada)
    monkeypatch.setattr("app.telegram.TelegramSender.start", lambda self: None)
    monkeypatch.setattr("app.telegram.TelegramSender.join", lambda self, timeout=None: None)
    monkeypatch.setattr("app.telegram.CommandPoller.start", lambda self: None)
    monkeypatch.setattr("app.telegram.CommandPoller.join", lambda self, timeout=None: None)
    with TestClient(create_app(cfg, start_threads=True)):
        pass
    assert any(isinstance(v, TelegramSender) for v in vigiados)
