"""Seller queue inside the worker cycle."""

from datetime import timedelta

from app import limites as limites_mod
from app.db import utcnow
from app.models import Notification, Search, Seller
from app.settings_store import set_setting
from app.wallapop.client import WallapopBlocked
from app.worker import Worker
from tests.factories import make_listing, make_search, make_worker
from tests.fakes import FakePool, FakeWallapopClient, detail, item


def test_balde_de_vendedor_nao_estoura_com_stats_da_conta_nova(sf, cfg):
    from tests.test_fila_vendedores import waiting_notification

    registrado = int((utcnow() - timedelta(days=3)).timestamp() * 1000)
    waiting_notification(sf, utcnow(), seller_id="v1")
    with sf() as s:
        limites_mod.registrar_consumo(s, vendedores=1199)
        s.commit()
    client = FakeWallapopClient(
        pages=[[item("novo", user_id="v1")]],
        details={"novo": detail("novo")},
        sellers={"v1": {"id": "v1", "registrado_em_ms": registrado, "tipo": "normal", "raw": {}}},
    )

    make_worker(sf, cfg, client=client)[0].loop_once()

    assert client.seller_calls == ["v1"]
    assert client.seller_stats_calls == []
    with sf() as s:
        assert limites_mod.resta_vendedores(s) == 0
        assert s.get(Seller, "v1").vendas is None


def test_worker_libera_vendedor_antes_da_primeira_pagina(sf, cfg):
    from tests.test_fila_vendedores import waiting_notification

    nid = waiting_notification(sf, utcnow())
    observed = []

    class OrderedClient(FakeWallapopClient):
        def search_page(self, params, next_page=None):
            with sf() as s:
                observed.append(s.get(Notification, nid).status)
            return super().search_page(params, next_page)

    client = OrderedClient(
        pages=[[]],
        sellers={"seller-1": {"registrado_em_ms": 1_500_000_000_000, "tipo": "normal", "raw": {}}},
    )
    make_worker(sf, cfg, client=client)[0].loop_once()
    assert observed and all(status == "pending" for status in observed)
    assert client.seller_calls == ["seller-1"]


def test_worker_bloqueio_vendedor_freia_avisa_e_para_api_no_ciclo(sf, cfg):
    from tests.test_fila_vendedores import waiting_notification

    nid = waiting_notification(sf, utcnow())
    with sf() as s:
        set_setting(s, "error_chat_id", "-9")
        make_listing(s, s.query(Search).one(), seller_id="historic")
        s.commit()

    class BlockedSeller(FakeWallapopClient):
        def user_profile(self, user_id):
            self.seller_calls.append(user_id)
            raise WallapopBlocked("HTTP 429")

    client = BlockedSeller(pages=[[item("unused")]])
    make_worker(sf, cfg, client=client)[0].loop_once()
    with sf() as s:
        assert s.get(Notification, nid).status == "waiting_seller"
        assert limites_mod.fator_do_freio(s) == 70
        assert s.query(Notification).filter_by(reason="ops").count() == 1
    assert client.seller_calls == ["seller-1"]
    assert client.search_calls == client.detail_calls == []


def test_worker_backfill_um_por_120_segundos_com_debito(sf, cfg):
    now = utcnow()
    with sf() as s:
        search = make_search(s, active=False)
        for index in range(3):
            make_listing(
                s, search, seller_id=f"h{index}", first_seen_at=now + timedelta(seconds=index)
            )
        s.commit()
    client = FakeWallapopClient()
    worker, clock = make_worker(sf, cfg, client=client)
    worker.loop_once()
    assert client.seller_calls == ["h2"]
    clock[0] += 119
    worker.loop_once()
    assert client.seller_calls == ["h2"]
    clock[0] += 1
    worker.loop_once()
    assert client.seller_calls == ["h2", "h1"]
    with sf() as s:
        assert limites_mod.resta_vendedores(s) == 1198


def test_worker_espera_dinamica_respeita_proxima_tentativa(sf, cfg, monkeypatch):
    from tests.test_fila_vendedores import waiting_notification

    now = utcnow()
    nid = waiting_notification(sf, now)
    with sf() as s:
        s.get(Notification, nid).seller_next_attempt_at = now + timedelta(seconds=2)
        s.commit()
    monkeypatch.setattr("app.fila_vendedores.utcnow", lambda: now)

    class OneWait:
        def __init__(self):
            self.delays = []

        def wait(self, delay):
            self.delays.append(delay)
            return True

    stop = OneWait()
    Worker(sf, cfg, FakeWallapopClient(), FakePool([]), stop_event=stop).run()
    assert stop.delays == [2.0]


def test_worker_nao_morre_se_leitura_da_agenda_falha(sf, cfg, monkeypatch):
    from sqlalchemy.exc import OperationalError

    def locked(_sf):
        raise OperationalError("select agenda", {}, Exception("database is locked"))

    monkeypatch.setattr("app.worker.segundos_ate_proximo_vendedor", locked)

    class StopAfterWait:
        def wait(self, delay):
            assert delay == 5.0
            return True

    Worker(sf, cfg, FakeWallapopClient(), FakePool([]), stop_event=StopAfterWait()).run()
