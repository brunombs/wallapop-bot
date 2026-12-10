"""Worker loop: what is due, the order of each cycle and the effective config."""

from datetime import datetime, timedelta

import pytest

from app.db import MADRID, utcnow
from app.models import Analysis, Notification, Search
from app.worker import Worker, full_sweep_due, incremental_due
from tests.factories import make_listing, make_search, make_worker
from tests.fakes import FakePool, FakeWallapopClient, item


def _search(**kw):
    defaults = dict(
        name="s", url="u", api_params="{}", chat_id="-1", baseline_done=True, interval_minutes=5
    )
    defaults.update(kw)
    return Search(**defaults)


def test_incremental_vence_quando_o_intervalo_passa():
    now = utcnow()
    assert incremental_due(_search(last_incremental_at=None), now) is True
    recent = _search(last_incremental_at=now - timedelta(minutes=2))
    assert incremental_due(recent, now) is False
    old = _search(last_incremental_at=now - timedelta(minutes=6))
    assert incremental_due(old, now) is True
    assert incremental_due(_search(baseline_done=False), now) is False


def test_varredura_completa_vence_uma_vez_por_dia_apos_a_hora():
    madrid_8h = datetime(2026, 7, 20, 8, 0, tzinfo=MADRID)
    madrid_6h = datetime(2026, 7, 20, 6, 0, tzinfo=MADRID)
    never = _search(full_sweep_done_at=None)
    assert full_sweep_due(never, madrid_8h, 7) is True
    assert full_sweep_due(never, madrid_6h, 7) is False
    done_today = _search(full_sweep_done_at=datetime(2026, 7, 20, 5, 30))
    assert full_sweep_due(done_today, madrid_8h, 7) is False
    done_yesterday = _search(full_sweep_done_at=datetime(2026, 7, 19, 5, 30))
    assert full_sweep_due(done_yesterday, madrid_8h, 7) is True


def test_completa_que_atravessou_a_meia_noite_nao_dispara_de_novo(sf, cfg):
    """The schedule uses the sweep's end, while `gone` coverage uses its start."""
    madrid_8h = datetime(2026, 7, 20, 8, 0, tzinfo=MADRID)
    atravessou = _search(
        last_full_sweep_at=datetime(2026, 7, 19, 23, 40),
        full_sweep_done_at=datetime(2026, 7, 20, 0, 20),
    )
    assert full_sweep_due(atravessou, madrid_8h, 7) is False


def test_loop_roda_baseline_e_incremental(sf, cfg):
    with sf() as s:
        make_search(s, baseline_done=False)
        s.commit()
    client = FakeWallapopClient(pages=[[item("a1")]])
    worker, _t = make_worker(sf, cfg, client=client)
    worker.loop_once()
    with sf() as s:
        search = s.query(Search).one()
        assert search.baseline_done is True
    assert worker.last_loop_at is not None


def test_fila_de_ia_roda_antes_da_coleta(sf, cfg, monkeypatch):
    """A slow sweep must not hold the LLM backlog."""
    import app.worker as worker_mod

    eventos = []

    class _ClienteComEventos(FakeWallapopClient):
        def search_page(self, params, next_page=None):
            eventos.append("coleta")
            return super().search_page(params, next_page)

    monkeypatch.setattr(
        worker_mod, "process_pending", lambda *_args, **_kwargs: eventos.append("ia") or 0
    )
    with sf() as s:
        make_search(s, baseline_done=False)
        s.commit()
    worker, _t = make_worker(sf, cfg, client=_ClienteComEventos(pages=[[item("a")]]))

    worker.loop_once()

    assert eventos[:2] == ["ia", "coleta"]


@pytest.mark.parametrize("api_params_invalido", ["{", "[]"])
def test_api_params_invalido_isola_so_a_busca_defeituosa(sf, cfg, api_params_invalido):
    """Broken `api_params` JSON must not abort other searches."""
    with sf() as s:
        make_search(
            s,
            name="defeituosa",
            api_params=api_params_invalido,
            interval_minutes=0,
            full_sweep_done_at=utcnow(),
        )
        valida = make_search(
            s,
            name="valida",
            api_params='{"keywords": "valida"}',
            interval_minutes=0,
            full_sweep_done_at=utcnow(),
        )
        s.commit()
        valida_id = valida.id

    client = FakeWallapopClient(pages=[[]])
    worker, _t = make_worker(sf, cfg, client=client)

    worker.loop_once()

    assert [call["params"]["keywords"] for call in client.search_calls] == ["valida"]
    with sf() as s:
        assert s.get(Search, valida_id).last_incremental_at is not None


def test_ciclo_acorda_a_espera_por_comparaveis(sf, cfg):
    """Analyses born without comparables get scored once the variant fills up."""
    from tests.factories import make_comparaveis
    from tests.test_analyze import PAYLOAD_IPHONE

    with sf() as s:
        # sweeps are up to date, or an empty full sweep would mark the target `gone`
        search = make_search(
            s,
            profile_key="iphone",
            min_score=70,
            last_incremental_at=utcnow(),
            full_sweep_done_at=utcnow(),
        )
        alvo = make_listing(s, search, price=320.0)
        alvo_id = alvo.id
        s.add(
            Analysis(
                listing_id=alvo_id,
                trigger="new",
                status="done",
                profile_key="iphone",
                is_product=True,
                score=None,
                ref_kind="none",
                extracted=PAYLOAD_IPHONE,
                variant_key="iphone_13_pro_128",
                confidence=1.0,
            )
        )
        make_comparaveis(s, search, [380.0, 400.0, 400.0, 420.0, 400.0])
        s.commit()

    worker, _t = make_worker(sf, cfg)
    worker.loop_once()

    with sf() as s:
        analise = s.query(Analysis).filter_by(listing_id=alvo_id).one()
        assert analise.ref_kind == "exact"
        assert analise.score == 84
        assert s.query(Notification).filter_by(listing_id=alvo_id).count() == 1


def test_feedback_humano_nao_altera_score_nem_decisao_do_worker(sf, cfg):
    """Human feedback is diagnostic and never changes score or decision."""
    from tests.factories import make_comparaveis
    from tests.test_analyze import PAYLOAD_IPHONE

    with sf() as s:
        search = make_search(
            s,
            profile_key="iphone",
            min_score=70,
            last_incremental_at=utcnow(),
            full_sweep_done_at=utcnow(),
        )
        ids = []
        for veredito in (None, "ruim"):
            listing = make_listing(s, search, price=320.0)
            ids.append(listing.id)
            s.add(
                Analysis(
                    listing_id=listing.id,
                    trigger="new",
                    status="done",
                    profile_key="iphone",
                    is_product=True,
                    score=None,
                    ref_kind="none",
                    extracted=PAYLOAD_IPHONE,
                    variant_key="iphone_13_pro_128",
                    confidence=1.0,
                    human_verdict=veredito,
                    human_note="nao compraria" if veredito else None,
                    evaluated_at=utcnow() if veredito else None,
                    evaluation_score=65 if veredito else None,
                    evaluation_min_score=70 if veredito else None,
                )
            )
        make_comparaveis(s, search, [380.0, 400.0, 400.0, 420.0, 400.0])
        s.commit()

    worker, _t = make_worker(sf, cfg)
    worker.loop_once()

    with sf() as s:
        analyses = s.query(Analysis).filter(Analysis.listing_id.in_(ids)).all()
        assert {analysis.score for analysis in analyses} == {84}
        assert s.query(Notification).filter(Notification.listing_id.in_(ids)).count() == 2
        avaliada = next(a for a in analyses if a.human_verdict == "ruim")
        assert avaliada.evaluation_score == 65
        assert avaliada.evaluation_min_score == 70


def test_incremental_due_ganha_ruido_por_busca_e_ciclo(sf, cfg):
    """Jitter spreads searches out without changing the average interval."""
    from app import limites

    agora = datetime(2026, 8, 7, 12, 30)
    vencidas = 0
    for search_id in range(1, 60):
        busca = _search(
            id=search_id, interval_minutes=10, last_incremental_at=agora - timedelta(minutes=10)
        )
        ruido = limites.ruido_do_intervalo(search_id, agora)
        assert incremental_due(busca, agora) is (ruido <= 0)
        vencidas += int(incremental_due(busca, agora))
    assert 0 < vencidas < 59  # neither all at once nor none


def test_pool_de_ia_reconstruido_so_quando_a_assinatura_muda(sf, cfg):
    from app.settings_store import set_settings

    construidos = []

    def _fabrica(cfg_efetiva, _sf):
        construidos.append(cfg_efetiva)
        return FakePool([])

    worker = Worker(
        sf,
        cfg,
        client=FakeWallapopClient(pages=[[]]),
        pool=FakePool([]),
        pool_factory=_fabrica,
        clock=lambda: 1000.0,
    )
    inicial = worker.pool
    worker.loop_once()
    assert worker.pool is inicial and construidos == []  # empty database: no change
    with sf() as s:
        set_settings(s, {"gemini_api_key": "nova"})
    worker.loop_once()
    # routes and the poller read the public property
    assert worker.pool is not inicial
    assert worker.pool is worker._pool
    assert construidos[-1].gemini_api_key == "nova"
    novo = worker.pool
    worker.loop_once()
    assert worker.pool is novo  # same signature: not rebuilt


def test_config_efetiva_do_banco_vale_no_ciclo(sf, cfg):
    from app.settings_store import set_settings

    with sf() as s:
        set_settings(s, {"poda_payload_dias": "3"})
    worker, _t = make_worker(sf, cfg, poda_payload_dias=7)
    worker.loop_once()
    assert worker.cfg_efetiva.poda_payload_dias == 3


def test_erro_generico_do_wallapop_nao_derruba_o_loop(sf, cfg):
    from app.wallapop.client import WallapopError

    class _ErroClient(FakeWallapopClient):
        def search_page(self, params, next_page=None):
            raise WallapopError("HTTP 500")

    with sf() as s:
        make_search(s)  # due: baseline done, never swept
        s.commit()
    worker, _t = make_worker(sf, cfg, client=_ErroClient())
    worker.loop_once()  # must not propagate
    assert worker.last_loop_at is not None
