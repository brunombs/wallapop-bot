"""Page and detail budgets, and the warnings about them."""

import logging
from datetime import datetime, timedelta

import pytest

from app import limites as limites_mod
from app.db import utcnow
from app.models import Notification, Search
from app.settings_store import get_setting, set_setting
from tests.factories import make_duas_buscas, make_search, make_worker
from tests.fakes import FakeWallapopClient, item


def test_teto_de_paginas_esgotado_pula_as_varreduras(sf, cfg):
    from app import limites

    with sf() as s:
        make_search(s)
        limites.registrar_consumo(s, paginas=100000)
        s.commit()
    client = FakeWallapopClient(pages=[[item("a1")]])
    worker, _t = make_worker(sf, cfg, client=client)
    worker.loop_once()
    assert client.search_calls == []


def test_aviso_de_cota_sem_canal_nao_grava_carimbo(sf, cfg, caplog):
    """With no ops destination, the warning stays eligible for the next try."""
    with sf() as s:
        limites_mod.registrar_consumo(s, vendedores=960)
        s.commit()
    worker, _ = make_worker(sf, cfg)

    with caplog.at_level(logging.WARNING, logger="app.worker"):
        worker._avisar_uso_das_coletas()

    assert "canal de operacoes nao configurado" in caplog.text
    with sf() as s:
        assert get_setting(s, "alerta_uso_vendedores_dia") == ""


def test_aviso_de_cota_sem_canal_loga_uma_vez_so(sf, cfg, caplog):
    """With no channel the warning is logged once, not every cycle."""
    with sf() as s:
        limites_mod.registrar_consumo(s, vendedores=960)
        s.commit()
    worker, _ = make_worker(sf, cfg)

    with caplog.at_level(logging.WARNING, logger="app.worker"):
        for _ in range(3):
            worker._avisar_uso_das_coletas()

    assert caplog.text.count("canal de operacoes nao configurado") == 1


def test_consumo_do_ciclo_e_contabilizado(sf, cfg):
    from app import limites

    with sf() as s:
        make_search(s, baseline_done=False)
        s.commit()
    client = FakeWallapopClient(pages=[[item("a1")]])
    worker, _t = make_worker(sf, cfg, client=client)
    worker.loop_once()
    with sf() as s:
        assert limites.resta_paginas(s) < limites.teto(s, limites.CHAVE_PAGINAS_HORA)


def test_busca_que_nem_varreu_nao_ganha_o_nivel_zero_de_graca(sf, cfg):
    """Forgiveness needs a clean sweep, not a cycle where none was due."""
    with sf() as s:
        busca = make_search(
            s, interval_minutes=600, last_incremental_at=utcnow(), full_sweep_done_at=utcnow()
        )
        busca.block_level = 2
        busca.blocked_until = utcnow() - timedelta(seconds=1)
        s.commit()
    worker, _t = make_worker(sf, cfg, client=FakeWallapopClient(pages=[[]]))
    worker.loop_once()
    with sf() as s:
        assert s.query(Search).one().block_level == 2


def test_uso_de_detalhes_avisa_em_oitenta_e_cem_sem_repetir(sf, cfg):
    with sf() as s:
        set_setting(s, "error_chat_id", "-9")
        limites_mod.registrar_consumo(s, detalhes=1600)
        s.commit()
    worker, _t = make_worker(sf, cfg)

    worker.loop_once()
    worker.loop_once()
    with sf() as s:
        textos = [n.text for n in s.query(Notification).filter_by(reason="ops")]
        assert len(textos) == 1
        assert "Detalhes" in textos[0] and "80%" in textos[0]
        limites_mod.registrar_consumo(s, detalhes=400)
        s.commit()

    worker.loop_once()
    worker = make_worker(sf, cfg)[0]
    worker.loop_once()  # the stamp survives a restart
    with sf() as s:
        textos = [n.text for n in s.query(Notification).filter_by(reason="ops")]
        assert len(textos) == 2
        assert "Detalhes" in textos[1] and "100%" in textos[1]


def test_uso_de_vendedores_avisa_em_oitenta_e_cem_sem_repetir(sf, cfg):
    with sf() as s:
        set_setting(s, "error_chat_id", "-9")
        limites_mod.registrar_consumo(s, vendedores=960)
        s.commit()
    worker, _t = make_worker(sf, cfg)

    worker.loop_once()
    worker.loop_once()
    with sf() as s:
        textos = [n.text for n in s.query(Notification).filter_by(reason="ops")]
        assert len(textos) == 1
        assert "Vendedores" in textos[0] and "80%" in textos[0]
        limites_mod.registrar_consumo(s, vendedores=240)
        s.commit()

    worker.loop_once()
    with sf() as s:
        textos = [n.text for n in s.query(Notification).filter_by(reason="ops")]
        assert len(textos) == 2
        assert "Vendedores" in textos[1] and "100%" in textos[1]


@pytest.mark.parametrize(
    "tipo,quantidade",
    [
        ("detalhes", 2000),
        ("vendedores", 1200),
    ],
)
def test_uso_que_salta_direto_a_cem_avisa_oitenta_e_cem(sf, cfg, tipo, quantidade):
    with sf() as s:
        set_setting(s, "error_chat_id", "-9")
        limites_mod.registrar_consumo(s, **{tipo: quantidade})
        s.commit()

    make_worker(sf, cfg)[0].loop_once()

    with sf() as s:
        textos = [n.text for n in s.query(Notification).filter_by(reason="ops")]
        assert len(textos) == 2
        assert "80%" in textos[0]
        assert "100%" in textos[1]


def _zera_o_gasto(sf):
    with sf() as s:
        for chave in (
            limites_mod.CHAVE_GASTO_PAGINAS_DIA,
            limites_mod.CHAVE_GASTO_PAGINAS_HORA,
            limites_mod.CHAVE_GASTO_DETALHES_DIA,
        ):
            set_setting(s, chave, "")
        s.commit()


def test_teto_esgotado_avisa_uma_vez_e_rearma_quando_a_janela_abre(sf, cfg):
    """An exhausted hourly budget warns once and rearms when the window opens.

    Otherwise the bot goes quiet while every health check looks fine.
    """
    with sf() as s:
        set_setting(s, "error_chat_id", "-9")
        make_search(s)
        limites_mod.registrar_consumo(s, paginas=100000)
        s.commit()
    client = FakeWallapopClient(pages=[[item("a1")]])
    worker, _t = make_worker(sf, cfg, client=client)
    worker.loop_once()
    worker.loop_once()
    assert client.search_calls == []
    with sf() as s:
        ops = s.query(Notification).filter_by(reason="ops").all()
        assert len(ops) == 1  # once per episode, not every cycle
        assert "teto" in ops[0].text.lower()
    _zera_o_gasto(sf)
    worker.loop_once()  # window open: sweeps again and rearms the warning
    assert client.search_calls != []
    with sf() as s:
        limites_mod.registrar_consumo(s, paginas=100000)
        s.commit()
    worker.loop_once()
    with sf() as s:
        assert s.query(Notification).filter_by(reason="ops").count() == 2


def test_teto_esgotado_nao_retem_o_aviso_de_normalizacao(sf, cfg):
    """The early return must not swallow a pending recovery message."""
    with sf() as s:
        set_setting(s, "error_chat_id", "-9")
        make_search(s)
        s.commit()
    client = FakeWallapopClient()
    client.raise_blocked = True
    worker, _t = make_worker(sf, cfg, client=client, block_alert_minutes=0)
    worker.loop_once()
    with sf() as s:
        s.query(Search).one().blocked_until = utcnow() - timedelta(seconds=1)
        set_setting(s, limites_mod.CHAVE_PAUSA_ATE, (utcnow() - timedelta(seconds=1)).isoformat())
        limites_mod.registrar_consumo(s, paginas=100000)
        s.commit()
    worker.loop_once()
    with sf() as s:
        textos = [n.text for n in s.query(Notification).filter_by(reason="ops")]
    assert any("normalizadas" in t for t in textos)


def test_completa_cede_a_vez_quando_o_teto_esta_no_fim(sf, cfg, monkeypatch):
    """Incrementals produce alerts, so the full sweep yields the budget to them."""
    agora = datetime(2026, 12, 9, 8, 0, 30)
    monkeypatch.setattr("app.worker.utcnow", lambda: agora)
    with sf() as s:
        make_duas_buscas(s)
        sobra = limites_mod.reserva_para_incrementais([5, 5], agora) + 2
        limites_mod.registrar_consumo(
            s, paginas=limites_mod.teto(s, limites_mod.CHAVE_PAGINAS_HORA) - sobra
        )
        s.commit()
    client = FakeWallapopClient(pages=[[item("a1")]])
    worker, _t = make_worker(sf, cfg, client=client)
    worker.loop_once()
    with sf() as s:
        buscas = s.query(Search).all()
        assert all(b.last_incremental_at is not None for b in buscas)
        assert all(b.last_full_sweep_at is None for b in buscas)


def test_completa_nao_come_a_reserva_da_hora(sf, cfg, monkeypatch):
    """The full sweep must leave what incrementals still need this hour."""
    agora = datetime(2026, 12, 9, 8, 0, 30)
    monkeypatch.setattr("app.worker.utcnow", lambda: agora)
    with sf() as s:
        make_duas_buscas(s)
        for b in s.query(Search):
            b.last_incremental_at = agora
        set_setting(s, limites_mod.CHAVE_PAGINAS_HORA, "100")
        s.commit()
    client = FakeWallapopClient(pages=[[item(f"p{i}")] for i in range(300)])
    worker, _t = make_worker(sf, cfg, client=client)
    for _ in range(60):
        worker.loop_once(ia=False)
    with sf() as s:
        assert limites_mod.resta_paginas(s) >= 26


def test_baselines_dividem_as_paginas_disponiveis(sf, cfg):
    """A deep baseline must not use up the next search's pages."""
    with sf() as s:
        make_search(s, name="larga", baseline_done=False, api_params='{"keywords": "larga"}')
        make_search(s, name="estreita", baseline_done=False, api_params='{"keywords": "estreita"}')
        teto = limites_mod.teto(s, limites_mod.CHAVE_PAGINAS_HORA)
        limites_mod.registrar_consumo(s, paginas=teto - 2)
        s.commit()
    client = FakeWallapopClient(pages=[[item("a")], [item("b")], [item("c")]])
    worker, _t = make_worker(sf, cfg, client=client, max_pages=100)

    worker._run_sweeps()

    palavras = [call["params"]["keywords"] for call in client.search_calls]
    assert palavras == ["larga", "estreita"]


def test_primeira_busca_gira_entre_ciclos_com_uma_pagina_livre(sf, cfg):
    """A minimal budget must not always favor the lowest id."""
    with sf() as s:
        for nome in ("a", "b", "c"):
            make_search(s, name=nome, baseline_done=False, api_params=f'{{"keywords": "{nome}"}}')
        teto = limites_mod.teto(s, limites_mod.CHAVE_PAGINAS_HORA)
        limites_mod.registrar_consumo(s, paginas=teto - 1)
        s.commit()
    client = FakeWallapopClient(pages=[[item("p0")], [item("p1")], [item("p2")]])
    worker, _t = make_worker(sf, cfg, client=client, max_pages=100)

    worker._run_sweeps()
    _zera_o_gasto(sf)
    with sf() as s:
        teto = limites_mod.teto(s, limites_mod.CHAVE_PAGINAS_HORA)
        limites_mod.registrar_consumo(s, paginas=teto - 1)
        s.commit()
    worker._run_sweeps()

    primeiras = [call["params"]["keywords"] for call in client.search_calls]
    assert primeiras == ["a", "b"]


def test_buscas_identicas_compartilham_a_pagina_no_mesmo_ciclo(sf, cfg):
    """Identical searches share one request in the same cycle."""
    mesmos_params = '{"keywords": "macbook m1"}'
    with sf() as s:
        primeiro = make_search(
            s, name="sensor", baseline_done=False, notify_enabled=False, api_params=mesmos_params
        )
        segundo = make_search(
            s, name="alerta", baseline_done=False, notify_enabled=True, api_params=mesmos_params
        )
        ids = (primeiro.id, segundo.id)
        s.commit()
    client = FakeWallapopClient(pages=[[item("mac")]])
    worker, _t = make_worker(sf, cfg, client=client)

    worker._run_sweeps()

    assert len(client.search_calls) == 1
    with sf() as s:
        assert all(s.get(Search, search_id).baseline_done for search_id in ids)


def test_gasto_e_debitado_pagina_a_pagina(sf, cfg):
    """Spend is charged per page, so a watchdog kill cannot reset the budget."""

    class _EspiaSobra(FakeWallapopClient):
        def __init__(self, sf_, **kw):
            super().__init__(**kw)
            self._sf = sf_
            self.sobras = []

        def search_page(self, params, next_page=None):
            with self._sf() as s:
                self.sobras.append(limites_mod.resta_paginas(s))
            return super().search_page(params, next_page)

    with sf() as s:
        make_search(s, baseline_done=False)
        teto = limites_mod.teto(s, limites_mod.CHAVE_PAGINAS_HORA)
        s.commit()
    client = _EspiaSobra(sf, pages=[[item("a")], [item("b")], [item("c")]])
    worker, _t = make_worker(sf, cfg, client=client)
    for _ in range(3):
        worker.loop_once()
    # one turn per cycle, charged before the call goes out
    assert client.sobras == [teto - 1, teto - 2, teto - 3]


def test_completa_nao_encosta_na_reserva_de_detalhes(sf, cfg):
    """Detail refetches keep a daily reserve for new listings."""
    from types import SimpleNamespace

    worker, _t = make_worker(sf, cfg)
    contado = SimpleNamespace(paginas=0, detalhes=0)
    poucos = limites_mod.DETALHES_RESERVADOS_PARA_INCREMENTAIS - 1

    completa = worker._cfg_da_vez(1000, poucos, contado, reserva=6)
    incremental = worker._cfg_da_vez(1000, poucos, contado)

    assert completa.detail_budget_per_cycle == 0
    assert incremental.detail_budget_per_cycle == min(cfg.detail_budget_per_cycle, poucos)
