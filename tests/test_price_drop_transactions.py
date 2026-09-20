"""Confirmacao externa nao reserva conexoes nem bloqueia outro escritor."""
from datetime import timedelta

import pytest
from sqlalchemy import text

from app.ai.analyze import finish_price_drops, prepare_price_drop
from app.ai.confirm import confirm_batch
from app.db import utcnow
from app.models import Analysis, Listing, ListingSearch, Notification, Search
from app.sweeps import run_full_sweep, run_incremental
from tests.factories import make_listing, make_search
from tests.fakes import FakePool, FakeWallapopClient, detail, item, nota_fixa


def _seed(sf, *, old_detail=False, linked=True):
    with sf() as s:
        search = make_search(s, teto_eur=350, baseline_done=True)
        listing = make_listing(s, search, id="alvo", price=400,
                               detail_fetched_at=(utcnow() - timedelta(days=8)
                                                  if old_detail else utcnow()))
        analysis = Analysis(listing_id=listing.id, trigger="new", status="done",
                            profile_key="iphone", is_product=True,
                            variant_key="iphone_13_pro_128", condition="bom",
                            confidence=1.0, deal_confirmed=True)
        s.add(analysis)
        s.add(Notification(listing_id=listing.id, search_id=search.id,
                           chat_id=search.chat_id, reason="new", text="antigo",
                           status="sent", price_at=400))
        if not linked:
            search = make_search(s, teto_eur=350, baseline_done=True)
            listing.price = 320
        s.commit()
        return search.id, analysis.id


class WritingPool(FakePool):
    def __init__(self, sf, *, error=False, veto=False, mutate=None):
        super().__init__([])
        self.sf = sf
        self.error = error
        self.veto = veto
        self.mutate = mutate
        self.connections = []
        self.writes = []
        with sf() as first, sf() as second:
            first.connection()
            second.connection()

    def complete_json(self, *args, **kwargs):
        self.connections.append(self.sf.kw["bind"].pool.checkedout())
        with self.sf() as s:
            s.execute(text("PRAGMA busy_timeout=20"))
            s.execute(text("BEGIN IMMEDIATE"))
            s.execute(text("UPDATE searches SET name='escritor independente'"))
            if self.mutate is not None:
                self.mutate(s)
            s.commit()
            self.writes.append(True)
        if self.error:
            raise RuntimeError("provedor indisponivel")
        return [{"id": "alvo", "confirmado": not self.veto}], "fake-confirm"


@pytest.mark.parametrize("mode", ["incremental", "full", "detail", "vinculo"])
def test_confirmacao_recebe_sessao_chamadora_ja_fechada(sf, cfg, mode):
    search_id, _ = _seed(sf, old_detail=mode == "detail", linked=mode != "vinculo")
    pool = WritingPool(sf)
    client = FakeWallapopClient(
        pages=[[item("alvo", price=400 if mode == "detail" else 320)]],
        details={"alvo": detail("alvo", price=320)})
    if mode == "vinculo":
        with sf() as s:
            s.query(Analysis).one().deal_confirmed = None
            s.commit()
    if mode in {"incremental", "vinculo"}:
        run_incremental(sf, client, search_id, cfg, pool=pool)
    else:
        result = run_full_sweep(sf, client, search_id, cfg, pool=pool)
        assert result.drops == 1
    assert pool.connections == [0]
    assert pool.writes == [True]
    with sf() as s:
        alert = s.query(Notification).filter_by(search_id=search_id).one()
        assert alert.status == "pending"
        assert alert.price_at == 320
        assert s.query(Analysis).one().deal_confirmed is True


def test_confirm_batch_fecha_sessao_interna_antes_da_rede(sf, cfg):
    _, analysis_id = _seed(sf)
    pool = WritingPool(sf)
    confirm_batch(sf, pool, cfg, [("alvo", analysis_id)])
    assert pool.connections == [0]
    assert pool.writes == [True]


@pytest.mark.parametrize("outcome,expected_count,confirmed", [
    ("success", 2, True), ("failure", 2, None), ("veto", 0, False),
])
def test_finalizacao_deduplica_pares_e_preserva_falha_e_contadores(
        sf, cfg, outcome, expected_count, confirmed):
    search_id, analysis_id = _seed(sf)
    with sf() as s:
        second = make_search(s, teto_eur=350)
        second_id = second.id
        s.add(ListingSearch(listing_id="alvo", search_id=second_id))
        listing = s.get(Listing, "alvo")
        listing.price = 320
        s.get(Analysis, analysis_id).confirm_count = 3
        original_notification_id = s.query(Notification).one().id
        work = prepare_price_drop(s, cfg, listing, 400)
        s.commit()
    pool = WritingPool(sf, error=outcome == "failure", veto=outcome == "veto")

    count = finish_price_drops(sf, pool, cfg, [work, work], pontuar=nota_fixa(90))

    assert count == expected_count
    assert pool.connections == [0]
    assert pool.writes == [True]
    with sf() as s:
        analysis = s.get(Analysis, analysis_id)
        assert analysis.score == 90
        assert analysis.deal_confirmed is confirmed
        assert analysis.confirm_count == (3 if outcome == "failure" else 4)
        first = s.query(Notification).filter_by(search_id=search_id).one()
        assert first.id == original_notification_id
        if outcome == "veto":
            assert (first.status, first.price_at, first.text) == ("sent", 400, "antigo")
            assert s.query(Notification).count() == 1
        else:
            assert (first.status, first.price_at, first.reason) == (
                "pending", 320, "price_drop")
            second = s.query(Notification).filter_by(search_id=second_id).one()
            assert (second.status, second.price_at, second.reason) == (
                "pending", 320, "new")
            assert s.query(Notification).count() == 2


@pytest.mark.parametrize("change", ["discard", "disable", "pending"])
def test_finalizacao_reavalia_candidatura_depois_da_rede(sf, cfg, change):
    search_id, _ = _seed(sf)
    with sf() as s:
        listing = s.get(Listing, "alvo")
        listing.price = 320
        work = prepare_price_drop(s, cfg, listing, 400)
        s.commit()

    def mutate(session):
        if change == "discard":
            session.get(Listing, "alvo").discarded = True
        elif change == "disable":
            session.get(Search, search_id).notify_enabled = False
        else:
            session.query(Notification).one().status = "pending"

    pool = WritingPool(sf, mutate=mutate)
    assert finish_price_drops(sf, pool, cfg, [work], pontuar=nota_fixa(90)) == 0
    assert pool.writes == [True]
    with sf() as s:
        notification = s.query(Notification).one()
        assert notification.text == "antigo"
        assert notification.price_at == 400
