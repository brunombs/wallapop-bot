"""Wallapop blocks, silent feed and AI backlog warnings."""

from datetime import datetime, timedelta

from app import limites as limites_mod
from app.db import utcnow
from app.models import Analysis, Notification, Search
from app.settings_store import set_setting
from app.wallapop.client import WallapopBlocked
from tests.factories import make_duas_buscas, make_listing, make_search, make_worker
from tests.fakes import FakePool, FakeWallapopClient, item


def test_bloqueio_pausa_a_busca_e_alerta_com_todas_paradas(sf, cfg):
    with sf() as s:
        set_setting(s, "error_chat_id", "-9")
        make_search(s)
        s.commit()
    client = FakeWallapopClient()
    client.raise_blocked = True
    worker, _fake_time = make_worker(sf, cfg, client=client, block_alert_minutes=0)
    worker.loop_once()
    with sf() as s:
        busca = s.query(Search).one()
        assert busca.block_level == 1
        assert busca.blocked_until > utcnow()
        # the only active search is blocked, so ops is alerted
        assert s.query(Notification).filter_by(reason="ops").count() == 1
        assert limites_mod.coleta_pausada_ate(s) is not None
    chamadas = len(client.search_calls)
    worker.loop_once()  # paused: no request at all
    with sf() as s:
        assert s.query(Search).one().block_level == 1
    assert len(client.search_calls) == chamadas
    # the pause ends and Wallapop answers again: recovery message
    with sf() as s:
        s.query(Search).one().blocked_until = utcnow() - timedelta(seconds=1)
        _fim_da_pausa(s)
        s.commit()
    client.raise_blocked = False
    client.pages = [[]]
    worker.loop_once()
    with sf() as s:
        ops = s.query(Notification).filter_by(reason="ops").all()
        assert len(ops) == 2
        assert "normalizadas" in ops[1].text
        busca = s.query(Search).one()
        assert (busca.block_level, busca.blocked_until) == (0, None)
        assert limites_mod.get_setting(s, limites_mod.CHAVE_PAUSA_NIVEL) == "0"


def _fim_da_pausa(s):
    set_setting(s, limites_mod.CHAVE_PAUSA_ATE, (utcnow() - timedelta(seconds=1)).isoformat())


class _BloqueiaUma(FakeWallapopClient):
    """Blocks only the search with the target keywords."""

    def __init__(self, alvo, **kw):
        super().__init__(**kw)
        self.alvo = alvo

    def search_page(self, params, next_page=None):
        if params.get("keywords") == self.alvo:
            raise WallapopBlocked("HTTP 429")
        return super().search_page(params, next_page)


def test_bloqueio_de_uma_busca_pausa_a_coleta_inteira(sf, cfg):
    with sf() as s:
        set_setting(s, "error_chat_id", "-9")
        id_azarada, id_outra = make_duas_buscas(s)
        s.commit()
    client = _BloqueiaUma("azarada", pages=[[item("a1")]])
    worker, _t = make_worker(sf, cfg, client=client, block_alert_minutes=0)
    worker.loop_once()
    with sf() as s:
        assert s.get(Search, id_azarada).block_level == 1
        assert s.get(Search, id_outra).block_level in (0, None)
        # the rest of the round waits for the pause instead of hitting a blocked IP
        assert s.get(Search, id_outra).last_incremental_at is None
        assert limites_mod.coleta_pausada_ate(s) is not None
        assert s.query(Notification).filter_by(reason="ops").count() == 1


def test_bloqueio_imediato_avisa_uma_vez_ate_o_freio_voltar_a_cem(sf, cfg):
    with sf() as s:
        set_setting(s, "error_chat_id", "-9")
        id_azarada, _ = make_duas_buscas(s)
        s.commit()
    client = _BloqueiaUma("azarada", pages=[[]])
    worker, _t = make_worker(sf, cfg, client=client)

    worker.loop_once()
    with sf() as s:
        assert s.query(Notification).filter_by(reason="ops").count() == 1
        s.get(Search, id_azarada).blocked_until = utcnow() - timedelta(seconds=1)
        _fim_da_pausa(s)
        s.commit()

    # A new Worker proves the dedup does not depend on process memory.
    worker = make_worker(sf, cfg, client=client)[0]
    worker.loop_once()
    with sf() as s:
        assert s.query(Notification).filter_by(reason="ops").count() == 1
        set_setting(s, limites_mod.CHAVE_FATOR, "100")
        s.get(Search, id_azarada).blocked_until = utcnow() - timedelta(seconds=1)
        _fim_da_pausa(s)
        s.commit()

    worker.loop_once()
    with sf() as s:
        assert s.query(Notification).filter_by(reason="ops").count() == 2


def test_alerta_imediato_nao_repete_enquanto_todas_seguem_bloqueadas(sf, cfg):
    with sf() as s:
        set_setting(s, "error_chat_id", "-9")
        make_duas_buscas(s)
        s.commit()
    client = FakeWallapopClient()
    client.raise_blocked = True
    worker, fake_time = make_worker(sf, cfg, client=client, block_alert_minutes=30)
    worker.loop_once()
    with sf() as s:
        assert s.query(Notification).filter_by(reason="ops").count() == 1
    # Simulates a restart mid-episode: the stored throttle factor still dedups.
    worker, fake_time = make_worker(sf, cfg, client=client, block_alert_minutes=30)
    fake_time[0] += 30 * 60
    worker.loop_once()
    with sf() as s:
        assert s.query(Notification).filter_by(reason="ops").count() == 1
    fake_time[0] += 30 * 60
    worker.loop_once()
    with sf() as s:  # once per episode
        assert s.query(Notification).filter_by(reason="ops").count() == 1


def test_bloqueio_corta_o_autofreio_uma_vez_por_ciclo(sf, cfg):
    from app import limites

    with sf() as s:
        make_duas_buscas(s)
        s.commit()
    client = FakeWallapopClient()
    client.raise_blocked = True
    worker, _t = make_worker(sf, cfg, client=client)
    worker.loop_once()
    with sf() as s:
        # two searches blocked in one cycle count as a single throttle cut
        assert limites.fator_do_freio(s) == 70


def test_feed_mudo_avisa_uma_vez_por_episodio(sf, cfg, monkeypatch):
    agora = datetime(2099, 1, 1)
    monkeypatch.setattr("app.worker.utcnow", lambda: agora)
    with sf() as s:
        set_setting(s, "error_chat_id", "-9")
        make_search(s, interval_minutes=0, full_sweep_done_at=agora)
        make_search(s, interval_minutes=0, full_sweep_done_at=agora)
        s.commit()
    client = FakeWallapopClient(pages=[[]])
    worker, _t = make_worker(sf, cfg, client=client)
    for _ in range(2):
        worker.loop_once()
    with sf() as s:
        assert s.query(Notification).filter_by(reason="ops").count() == 0
    worker.loop_once()
    with sf() as s:
        ops = s.query(Notification).filter_by(reason="ops").all()
        assert len(ops) == 1
        assert "emudeceu" in ops[0].text
    worker.loop_once()
    with sf() as s:
        assert s.query(Notification).filter_by(reason="ops").count() == 1


def test_busca_com_config_invalida_nao_desarma_o_detector_de_feed_mudo(sf, cfg, monkeypatch):
    """A search with broken `api_params` must not disarm the silent-feed detector."""
    agora = datetime(2099, 1, 1)
    monkeypatch.setattr("app.worker.utcnow", lambda: agora)
    with sf() as s:
        set_setting(s, "error_chat_id", "-9")
        make_search(s, interval_minutes=0, full_sweep_done_at=agora)
        make_search(s, interval_minutes=0, full_sweep_done_at=agora)
        make_search(s, interval_minutes=0, full_sweep_done_at=agora, api_params="{")
        s.commit()
    client = FakeWallapopClient(pages=[[]])
    worker, _t = make_worker(sf, cfg, client=client)
    for _ in range(3):
        worker.loop_once()
    with sf() as s:
        ops = s.query(Notification).filter_by(reason="ops").all()
        assert len(ops) == 1
        assert "emudeceu" in ops[0].text


def test_uma_busca_com_itens_desarma_o_detector_de_feed_mudo(sf, cfg):
    with sf() as s:
        set_setting(s, "error_chat_id", "-9")
        make_search(s, interval_minutes=0, api_params='{"keywords": "vazia"}')
        make_search(s, interval_minutes=0, api_params='{"keywords": "cheia"}')
        s.commit()

    class _SoUmaTrazItens(FakeWallapopClient):
        def search_page(self, params, next_page=None):
            self.pages = [[item("visto")]] if params.get("keywords") == "cheia" else [[]]
            return super().search_page(params, next_page)

    worker, _t = make_worker(sf, cfg, client=_SoUmaTrazItens())
    for _ in range(5):
        worker.loop_once()
    with sf() as s:
        assert s.query(Notification).filter_by(reason="ops").count() == 0


def test_backlog_alerta_uma_vez_por_dia(sf, cfg):
    from app.ai.providers import AllProvidersExhausted

    with sf() as s:
        set_setting(s, "error_chat_id", "-9")
        search = make_search(s)
        search.full_sweep_done_at = utcnow()
        for _ in range(3):
            listing = make_listing(s, search)
            s.add(Analysis(listing_id=listing.id, trigger="new"))
        s.commit()
    pool = FakePool([AllProvidersExhausted("fim"), AllProvidersExhausted("fim")])
    worker, _t = make_worker(sf, cfg, pool=pool, ai_backlog_alert=3)
    worker.loop_once()
    worker.loop_once()
    with sf() as s:
        assert s.query(Notification).filter_by(reason="ops").count() == 1


def test_backlog_de_ia_avisa_como_rotina(sf, cfg, monkeypatch):
    """An exhausted quota is routine, not an alarm."""
    import app.worker as worker_mod

    avisos = []
    monkeypatch.setattr(worker_mod, "notify_ops", lambda s, t, rotina=False: avisos.append(rotina))
    with sf() as s:
        set_setting(s, "error_chat_id", "-9")
        search = make_search(s)
        search.full_sweep_done_at = utcnow()
        for _ in range(3):
            listing = make_listing(s, search)
            s.add(Analysis(listing_id=listing.id, trigger="new"))
        s.commit()
    worker, _t = make_worker(sf, cfg, ai_backlog_alert=3)

    worker._check_backlog()

    assert avisos == [True]
