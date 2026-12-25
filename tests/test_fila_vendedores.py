"""The queue persists deadline and attempts without holding a session during network calls."""

import logging
from datetime import UTC, datetime, timedelta

import pytest

from app import limites
from app.db import utcnow
from app.models import Analysis, Notification, Seller
from app.telegram import enqueue_alert
from app.wallapop.client import WallapopBlocked, WallapopError
from tests.factories import make_listing, make_search
from tests.fakes import FakeWallapopClient


def waiting_notification(sf, now, *, seller_id="seller-1", block=False):
    with sf() as s:
        search = make_search(s, bloquear_vendedor_suspeito=block)
        listing = make_listing(s, search, seller_id=seller_id)
        analysis = Analysis(listing_id=listing.id, trigger="new", status="done", score=90)
        s.add(analysis)
        s.flush()
        enqueue_alert(s, listing, analysis, "new", search)
        s.flush()
        row = s.query(Notification).filter_by(listing_id=listing.id).one()
        row.created_at = now
        row.seller_deadline_at = now + timedelta(seconds=120)
        row.seller_next_attempt_at = now
        s.commit()
        return row.id


def test_enqueue_sem_cache_espera_vendedor(sf):
    with sf() as s:
        search = make_search(s)
        listing = make_listing(s, search, seller_id="seller-1")
        analysis = Analysis(listing_id=listing.id, trigger="new", score=90)
        s.add(analysis)
        enqueue_alert(s, listing, analysis, "new", search)
        s.commit()
        row = s.query(Notification).one()
        assert row.status == "waiting_seller"
        assert row.seller_attempts == 0
        assert row.seller_next_attempt_at == row.created_at
        assert row.seller_deadline_at == row.created_at + timedelta(seconds=120)


@pytest.mark.parametrize(
    "fresh,days,sales,want",
    [
        (True, 100, None, "pending"),
        (True, 10, 2, "pending"),
        (True, 10, None, "waiting_seller"),
        (False, 100, 2, "waiting_seller"),
    ],
)
def test_enqueue_cache_so_libera_quando_fresco_e_completo(sf, fresh, days, sales, want):
    now = utcnow()
    with sf() as s:
        s.add(
            Seller(
                id="seller-1",
                situacao="ok",
                vendas=sales,
                registrado_em=now - timedelta(days=days),
                visto_em=now - timedelta(days=0 if fresh else 8),
            )
        )
        search = make_search(s)
        listing = make_listing(s, search, seller_id="seller-1")
        analysis = Analysis(listing_id=listing.id, trigger="new", score=90)
        s.add(analysis)
        enqueue_alert(s, listing, analysis, "new", search)
        s.commit()
        row = s.query(Notification).one()
        assert row.status == want
        if want == "pending":
            assert row.seller_deadline_at is None


def test_enqueue_sem_id_libera_com_motivo(sf):
    with sf() as s:
        search = make_search(s)
        listing = make_listing(s, search)
        analysis = Analysis(listing_id=listing.id, trigger="new", score=90)
        s.add(analysis)
        enqueue_alert(s, listing, analysis, "new", search)
        s.commit()
        row = s.query(Notification).one()
        assert row.status == "pending"
        assert row.seller_error_kind == "missing_id"


def test_reenfileirar_nao_reinicia_prazo_de_quem_ja_espera(sf):
    now = utcnow() - timedelta(seconds=40)
    nid = waiting_notification(sf, now)
    with sf() as s:
        from app.models import Listing, Search

        row = s.get(Notification, nid)
        row.seller_attempts = 2
        s.commit()
        enqueue_alert(
            s,
            s.get(Listing, row.listing_id),
            s.query(Analysis).one(),
            "new",
            s.get(Search, row.search_id),
        )
        s.commit()
        assert row.created_at == now
        assert row.seller_deadline_at == now + timedelta(seconds=120)
        assert row.seller_attempts == 2


def test_fila_consulta_e_libera_alerta_com_vendedor(sf):
    from app.fila_vendedores import processar_fila_vendedores

    now = utcnow()
    nid = waiting_notification(sf, now)
    client = FakeWallapopClient(
        sellers={"seller-1": {"registrado_em_ms": 1_500_000_000_000, "tipo": "normal", "raw": {}}}
    )
    assert processar_fila_vendedores(sf, client, agora=now) == 1
    with sf() as s:
        row = s.get(Notification, nid)
        assert row.status == "pending"
        assert "Vendedor" not in row.text  # an ok seller is not shown
        assert row.seller_next_attempt_at is None
        assert row.seller_deadline_at is None
        assert row.seller_attempts == 1


def test_fila_registra_resultado_de_vendedor_correlacionado(sf, caplog):
    """The release keeps in the log the result that changed the notification."""
    from app.fila_vendedores import processar_fila_vendedores

    now = utcnow()
    notification_id = waiting_notification(sf, now)
    client = FakeWallapopClient(
        sellers={"seller-1": {"registrado_em_ms": 1_500_000_000_000, "tipo": "normal", "raw": {}}}
    )

    with caplog.at_level(logging.INFO, logger="app.fila_vendedores"):
        assert processar_fila_vendedores(sf, client, agora=now) == 1

    assert (
        f"notification_id={notification_id} status=pending seller_result=ready "
        "telegram_message_id=None"
    ) in caplog.text


class FailingClient(FakeWallapopClient):
    def user_profile(self, user_id):
        self.seller_calls.append(user_id)
        raise WallapopError("timeout")


def test_retries_persistem_e_prazo_libera_sem_quinta_chamada(sf):
    from app.fila_vendedores import processar_fila_vendedores, segundos_ate_proximo_vendedor

    now = utcnow()
    nid = waiting_notification(sf, now)
    client = FailingClient()
    for seconds, next_delay in [(0, 20), (20, 40), (60, 30), (90, 30)]:
        at = now + timedelta(seconds=seconds)
        assert processar_fila_vendedores(sf, client, agora=at) == 1
        assert segundos_ate_proximo_vendedor(sf, agora=at) == next_delay
        assert processar_fila_vendedores(sf, client, agora=at) == 0
        with sf() as s:
            assert s.get(Notification, nid).status == "waiting_seller"
    processar_fila_vendedores(sf, client, agora=now + timedelta(seconds=120))
    with sf() as s:
        row = s.get(Notification, nid)
        assert row.status == "pending"
        assert row.seller_error_kind == "temporary_failure"
        assert row.seller_attempts == 4
    assert client.seller_calls == ["seller-1"] * 4
    assert segundos_ate_proximo_vendedor(sf, agora=now) is None


@pytest.mark.parametrize(
    "kind,status",
    [
        ("missing_id", "pending"),
        # a deleted account does not alert
        ("not_found", "filtered"),
        ("quota_exhausted", "pending"),
    ],
)
def test_resultados_terminais_liberam_no_mesmo_ciclo(sf, kind, status):
    from app.fila_vendedores import processar_fila_vendedores
    from app.models import Listing

    now = utcnow()
    nid = waiting_notification(sf, now)
    with sf() as s:
        if kind == "missing_id":
            s.query(Listing).one().seller_id = None
        elif kind == "quota_exhausted":
            limites.registrar_consumo(s, vendedores=1200)
        s.commit()
    client = FakeWallapopClient()
    processar_fila_vendedores(sf, client, agora=now)
    with sf() as s:
        row = s.get(Notification, nid)
        assert row.status == status
        assert row.seller_error_kind == kind
    assert client.seller_calls == (["seller-1"] if kind == "not_found" else [])


def test_fila_reavalia_bloqueio_de_suspeito_antes_de_liberar(sf):
    from app.fila_vendedores import processar_fila_vendedores

    now = utcnow()
    nid = waiting_notification(sf, now, block=True)
    client = FakeWallapopClient(
        sellers={
            "seller-1": {
                "registrado_em_ms": int((now - timedelta(days=10)).timestamp() * 1000),
                "tipo": "normal",
                "raw": {},
            }
        },
        seller_stats={
            "seller-1": {"vendas": 0, "avaliacoes": 0, "denuncias": 0, "nota": None, "raw": {}}
        },
    )
    processar_fila_vendedores(sf, client, agora=now)
    with sf() as s:
        assert s.get(Notification, nid).status == "filtered"


def test_bloqueio_preserva_espera_agenda_retry_e_interrompe_lote(sf):
    from app.fila_vendedores import processar_fila_vendedores

    class BlockedClient(FakeWallapopClient):
        def user_profile(self, user_id):
            self.seller_calls.append(user_id)
            raise WallapopBlocked("HTTP 429")

    now = utcnow()
    nid = waiting_notification(sf, now)
    second = waiting_notification(sf, now, seller_id="seller-2")
    client = BlockedClient()
    with pytest.raises(WallapopBlocked):
        processar_fila_vendedores(sf, client, agora=now)
    with sf() as s:
        row = s.get(Notification, nid)
        assert row.status == "waiting_seller"
        assert row.seller_attempts == 1
        assert row.seller_next_attempt_at == now + timedelta(seconds=20)
        assert s.get(Notification, second).seller_attempts == 0
    assert client.seller_calls == ["seller-1"]


def test_consulta_ao_vendedor_acontece_sem_sessao_de_banco_aberta(sf):
    from contextlib import contextmanager

    from app.fila_vendedores import processar_fila_vendedores
    from app.worker import _ClienteContado

    active = []

    @contextmanager
    def tracked_sf():
        with sf() as s:
            active.append(s)
            try:
                yield s
            finally:
                active.remove(s)

    class ProbeClient(FakeWallapopClient):
        def user_profile(self, user_id):
            assert active == []
            return super().user_profile(user_id)

        def user_stats(self, user_id):
            assert active == []
            return super().user_stats(user_id)

    now = utcnow()
    nid = waiting_notification(sf, now)
    client = ProbeClient(
        sellers={
            "seller-1": {
                "registrado_em_ms": int((now - timedelta(days=10)).timestamp() * 1000),
                "tipo": "normal",
                "raw": {},
            }
        },
        seller_stats={"seller-1": {"vendas": 1, "raw": {}}},
    )
    processar_fila_vendedores(tracked_sf, _ClienteContado(client, tracked_sf), agora=now)
    with sf() as s:
        assert s.get(Notification, nid).status == "pending"


def test_uma_chamada_restante_preserva_perfil_sem_overshoot(sf):
    from app.fila_vendedores import processar_fila_vendedores
    from app.worker import _ClienteContado

    now = utcnow()
    nid = waiting_notification(sf, now)
    with sf() as s:
        limites.registrar_consumo(s, vendedores=1199)
        s.commit()
    client = FakeWallapopClient(
        sellers={
            "seller-1": {
                "registrado_em_ms": int((now - timedelta(days=10)).timestamp() * 1000),
                "tipo": "normal",
                "raw": {},
            }
        }
    )
    processar_fila_vendedores(sf, _ClienteContado(client, sf), agora=now)
    assert client.seller_calls == ["seller-1"]
    assert client.seller_stats_calls == []
    with sf() as s:
        assert limites.resta_vendedores(s) == 0
        assert s.get(Seller, "seller-1").registrado_em is not None
        row = s.get(Notification, nid)
        assert row.status == "pending"
        assert row.seller_error_kind == "quota_exhausted"


def test_backfill_escolhe_so_mais_recente_ativo_sem_cache_fresco(sf):
    from app.fila_vendedores import backfill_um_vendedor
    from app.worker import _ClienteContado

    now = utcnow()
    with sf() as s:
        search = make_search(s)
        for sid, age, status in [
            ("old", 9, "active"),
            ("new", 2, "active"),
            ("gone", 0, "gone"),
            ("cached", 0, "active"),
        ]:
            make_listing(
                s, search, seller_id=sid, status=status, first_seen_at=now - timedelta(days=age)
            )
        s.add(
            Seller(
                id="cached", registrado_em=now - timedelta(days=100), visto_em=now, situacao="ok"
            )
        )
        s.commit()
    client = FakeWallapopClient()  # 404 is terminal and stores a negative cache
    assert backfill_um_vendedor(sf, _ClienteContado(client, sf), agora=now) == 1
    assert client.seller_calls == ["new"]
    with sf() as s:
        assert s.get(Seller, "new").situacao == "sumiu"
        assert limites.resta_vendedores(s) == 1199


def test_backfill_nao_disputa_com_alerta_vencido(sf):
    from app.fila_vendedores import backfill_um_vendedor

    now = utcnow()
    waiting_notification(sf, now)
    client = FakeWallapopClient()
    assert backfill_um_vendedor(sf, client, agora=now) == 0
    assert client.seller_calls == []


@pytest.mark.parametrize(
    "spent,want,calls,balance",
    [
        (798, 1, ["seller-1"], 400),
        (799, 0, [], 401),
    ],
)
def test_backfill_reserva_duas_chamadas_acima_de_400(sf, spent, want, calls, balance):
    from app.fila_vendedores import backfill_um_vendedor
    from app.worker import _ClienteContado

    now = utcnow()
    with sf() as s:
        make_listing(s, make_search(s), seller_id="seller-1")
        limites.registrar_consumo(s, vendedores=spent)
        s.commit()
    client = FakeWallapopClient(
        sellers={
            "seller-1": {
                "registrado_em_ms": int((now - timedelta(days=10)).timestamp() * 1000),
                "tipo": "normal",
                "raw": {},
            }
        },
        seller_stats={"seller-1": {"vendas": 1, "raw": {}}},
    )
    assert backfill_um_vendedor(sf, _ClienteContado(client, sf), agora=now) == want
    assert client.seller_calls == client.seller_stats_calls == calls
    with sf() as s:
        assert limites.resta_vendedores(s) == balance


def test_backfill_reserva_usa_dia_de_madrid(sf, monkeypatch):
    from datetime import datetime

    import app.fila_vendedores as fila
    from app.worker import _ClienteContado

    utc = datetime(2026, 9, 3, 22, 30)
    monkeypatch.setattr(fila, "utcnow", lambda: utc)
    monkeypatch.setattr("app.vendedores.utcnow", lambda: utc)
    monkeypatch.setattr(limites, "now_madrid", lambda: datetime(2026, 9, 4, 0, 30))
    with sf() as s:
        make_listing(s, make_search(s), seller_id="seller-1")
        limites.registrar_consumo(s, vendedores=799)
        s.commit()
    client = FakeWallapopClient()
    assert fila.backfill_um_vendedor(sf, _ClienteContado(client, sf)) == 0
    assert client.seller_calls == []


def test_backfill_nao_antecipa_retry_de_vendedor_com_alerta_em_espera(sf):
    from app.fila_vendedores import backfill_um_vendedor

    now = utcnow()
    nid = waiting_notification(sf, now)
    with sf() as s:
        s.get(Notification, nid).seller_next_attempt_at = now + timedelta(seconds=20)
        s.commit()
    client = FakeWallapopClient()
    assert backfill_um_vendedor(sf, client, agora=now) == 0
    assert client.seller_calls == []


@pytest.mark.parametrize("limit", [1, 5])
def test_consulta_lenta_nao_empurra_prazo_nem_inicia_outro_vencido(sf, monkeypatch, limit):
    import app.fila_vendedores as fila

    now = utcnow()
    clock = [now]
    first = waiting_notification(sf, now)
    second = waiting_notification(sf, now, seller_id="seller-2")
    monkeypatch.setattr(fila, "utcnow", lambda: clock[0])

    class SlowClient(FailingClient):
        def user_profile(self, user_id):
            clock[0] += timedelta(seconds=125)
            return super().user_profile(user_id)

    client = SlowClient()
    fila.processar_fila_vendedores(sf, client, limite=limit)
    with sf() as s:
        assert s.get(Notification, first).status == "pending"
        assert s.get(Notification, second).status == "pending"
        assert s.get(Notification, second).seller_attempts == 0
    assert client.seller_calls == ["seller-1"]


def test_fila_cota_usa_dia_de_madrid(sf, monkeypatch):
    from datetime import datetime

    import app.fila_vendedores as fila
    from app.worker import _ClienteContado

    utc = datetime(2026, 9, 3, 22, 30)
    nid = waiting_notification(sf, utc)
    monkeypatch.setattr(fila, "utcnow", lambda: utc)
    monkeypatch.setattr("app.vendedores.utcnow", lambda: utc)
    monkeypatch.setattr(limites, "now_madrid", lambda: datetime(2026, 9, 4, 0, 30))
    with sf() as s:
        # The UTC day is exhausted, but Madrid already rolled over and alerts may query.
        limites.registrar_consumo(s, vendedores=1200, agora=utc)
        s.commit()
    client = FakeWallapopClient()
    fila.processar_fila_vendedores(sf, _ClienteContado(client, sf))
    assert client.seller_calls == ["seller-1"]
    with sf() as s:
        assert s.get(Notification, nid).seller_error_kind == "not_found"
        assert limites.resta_vendedores(s) == 1199


@pytest.mark.parametrize("operacao", ["fila", "backfill"])
def test_agora_explicito_utc_mantem_cota_no_dia_de_madrid(sf, monkeypatch, operacao):
    """A UTC scheduler clock must not keep the quota on the previous day."""
    import app.fila_vendedores as fila
    from app.worker import _ClienteContado

    agenda_utc = datetime(2026, 9, 3, 22, 30)
    madrugada_madrid = datetime(2026, 9, 4, 0, 30)
    monkeypatch.setattr(limites, "now_madrid", lambda: madrugada_madrid)
    with sf() as s:
        limites.registrar_consumo(s, vendedores=1200, agora=datetime(2026, 9, 3, 23, 30))
        if operacao == "fila":
            waiting_notification(sf, agenda_utc)
        else:
            make_listing(s, make_search(s), seller_id="seller-1")
        s.commit()

    client = FakeWallapopClient()
    if operacao == "fila":
        fila.processar_fila_vendedores(sf, _ClienteContado(client, sf), agora=agenda_utc)
    else:
        fila.backfill_um_vendedor(sf, _ClienteContado(client, sf), agora=agenda_utc)

    assert client.seller_calls == ["seller-1"]


def test_retry_de_stats_preserva_idade_e_mostra_no_alerta(sf):
    from app.fila_vendedores import processar_fila_vendedores

    now = utcnow()
    nid = waiting_notification(sf, now)

    class StatsFail(FakeWallapopClient):
        def user_stats(self, user_id):
            self.seller_stats_calls.append(user_id)
            raise WallapopError("stats timeout")

    registered = now - timedelta(days=10)
    client = StatsFail(
        sellers={
            "seller-1": {
                "registrado_em_ms": int(registered.replace(tzinfo=UTC).timestamp() * 1000),
                "tipo": "normal",
                "raw": {},
            }
        }
    )
    for offset in (0, 20, 60, 90, 120):
        processar_fila_vendedores(sf, client, agora=now + timedelta(seconds=offset))
    assert client.seller_calls == ["seller-1"]
    assert client.seller_stats_calls == ["seller-1"] * 4
    with sf() as s:
        row = s.get(Notification, nid)
        assert row.status == "pending"
        # 10 days without known sales is not suspicious: the row does not show
        assert "Vendedor" not in row.text


@pytest.mark.parametrize("status", ["sending", "delivery_unknown"])
def test_enqueue_nao_sobrescreve_envio_em_andamento_ou_ambiguo(sf, status):
    from app.models import Listing, Search

    nid = waiting_notification(sf, utcnow())
    with sf() as s:
        row = s.get(Notification, nid)
        row.status = status
        row.text = "mensagem reservada"
        s.commit()
        enqueue_alert(
            s,
            s.get(Listing, row.listing_id),
            s.query(Analysis).one(),
            "new",
            s.get(Search, row.search_id),
        )
        s.commit()
        assert row.status == status
        assert row.text == "mensagem reservada"


def test_texto_liberado_e_metadados_usam_mesmo_preco_e_nota(sf):
    from app.fila_vendedores import processar_fila_vendedores
    from app.models import Listing

    now = utcnow()
    nid = waiting_notification(sf, now)
    with sf() as s:
        s.query(Listing).one().price = 220
        s.query(Analysis).one().score = 95
        s.commit()
    client = FakeWallapopClient(
        sellers={"seller-1": {"registrado_em_ms": 1_500_000_000_000, "tipo": "normal", "raw": {}}}
    )
    processar_fila_vendedores(sf, client, agora=now)
    with sf() as s:
        row = s.get(Notification, nid)
        assert row.status == "pending"
        assert "220€" in row.text and "95/100" in row.text
        assert row.price_at == 220
        assert row.score == 95


def test_backfill_prioriza_anuncio_aceito_e_ignora_pulado(sf):
    from app.fila_vendedores import backfill_um_vendedor
    from app.worker import _ClienteContado

    now = utcnow()
    with sf() as s:
        search = make_search(s)
        pulado = make_listing(s, search, seller_id="v_pulado", first_seen_at=now)
        s.add(Analysis(listing_id=pulado.id, trigger="new", status="skipped", is_product=False))
        sem_analise = make_listing(
            s, search, seller_id="v_novo", first_seen_at=now - timedelta(hours=1)
        )
        aceito = make_listing(
            s, search, seller_id="v_aceito", first_seen_at=now - timedelta(days=2)
        )
        s.add(Analysis(listing_id=aceito.id, trigger="new", status="done", is_product=True))
        s.commit()
    assert sem_analise.seller_id == "v_novo"

    client = FakeWallapopClient()
    assert backfill_um_vendedor(sf, _ClienteContado(client, sf), agora=now) == 1
    assert backfill_um_vendedor(sf, _ClienteContado(client, sf), agora=now) == 1
    assert backfill_um_vendedor(sf, _ClienteContado(client, sf), agora=now) == 0
    assert client.seller_calls == ["v_aceito", "v_novo"]


def test_backfill_nao_empaca_em_conta_com_menos_de_7_dias(sf):
    """Sales of a very new account are never fetched, so it is already complete."""
    from app.fila_vendedores import backfill_um_vendedor
    from app.worker import _ClienteContado

    now = utcnow()
    with sf() as s:
        search = make_search(s)
        make_listing(s, search, seller_id="v_novissimo", first_seen_at=now)
        make_listing(s, search, seller_id="v_antigo", first_seen_at=now - timedelta(days=1))
        s.add(
            Seller(
                id="v_novissimo",
                registrado_em=now - timedelta(days=3),
                visto_em=now - timedelta(hours=1),
                situacao="ok",
            )
        )
        s.commit()
    client = FakeWallapopClient()
    assert backfill_um_vendedor(sf, _ClienteContado(client, sf), agora=now) == 1
    assert client.seller_calls == ["v_antigo"]


def test_backfill_completa_as_vendas_de_conta_entre_7_e_30_dias(sf):
    from app.fila_vendedores import _elegivel_backfill

    now = utcnow()
    with sf() as s:
        search = make_search(s)
        make_listing(s, search, seller_id="v_dez_dias", first_seen_at=now)
        s.add(
            Seller(
                id="v_dez_dias",
                registrado_em=now - timedelta(days=10),
                visto_em=now - timedelta(hours=1),
                situacao="ok",
            )
        )
        s.commit()
        assert s.execute(_elegivel_backfill([], now)).scalar_one() == "v_dez_dias"
