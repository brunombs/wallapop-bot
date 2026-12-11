"""Failure and interruption paths of the sweep round (`Worker._run_sweeps`)."""

import logging

import pytest

from app import limites
from app.db import utcnow
from app.models import Notification, Search
from app.settings_store import set_setting
from app.wallapop.client import WallapopBlocked, WallapopError, WallapopSchemaError
from tests.factories import make_search, make_worker
from tests.fakes import FakePool, FakeWallapopClient, item


class _Falha(FakeWallapopClient):
    """Raises `erro` for the search whose keywords are "azarada"."""

    def __init__(self, erro, **kw):
        super().__init__(pages=[[item("a1")]], **kw)
        self.erro = erro
        self.palavras = []

    def search_page(self, params, next_page=None):
        self.palavras.append(params["keywords"])
        if params["keywords"] == "azarada":
            raise self.erro
        return super().search_page(params, next_page)


def _buscas(sf, **kw):
    with sf() as s:
        a = make_search(s, name="azarada", api_params='{"keywords": "azarada"}', **kw)
        b = make_search(s, name="outra", api_params='{"keywords": "outra"}', **kw)
        set_setting(s, "error_chat_id", "-9")
        s.commit()
        return a.id, b.id


def _so_completa(sf):
    """Both searches due for the full sweep only."""
    return _buscas(sf, last_incremental_at=utcnow())


def _avisos(sf):
    with sf() as s:
        return s.query(Notification).filter_by(reason="ops").count()


@pytest.mark.parametrize("preparar", [_buscas, _so_completa])
def test_mudanca_de_formato_avisa_e_segue_para_a_proxima(sf, cfg, preparar):
    preparar(sf)
    client = _Falha(WallapopSchemaError("campo sumiu"))
    make_worker(sf, cfg, client=client)[0]._run_sweeps()

    assert "outra" in client.palavras
    assert _avisos(sf) == 1


@pytest.mark.parametrize(
    ("preparar", "trecho"),
    [
        (_buscas, "wallapop indisponivel na busca"),
        (_so_completa, "wallapop indisponivel na varredura completa da busca"),
    ],
)
def test_erro_do_wallapop_loga_e_segue(sf, cfg, caplog, preparar, trecho):
    preparar(sf)
    client = _Falha(WallapopError("timeout"))
    with caplog.at_level(logging.WARNING, logger="app.worker"):
        make_worker(sf, cfg, client=client)[0]._run_sweeps()

    assert "outra" in client.palavras
    assert [r for r in caplog.records if r.getMessage().startswith(trecho)]


def test_config_invalida_na_completa_loga_e_segue(sf, cfg, caplog):
    azarada, outra = _so_completa(sf)
    with sf() as s:
        s.get(Search, azarada).api_params = "nao e json"
        s.commit()
    with caplog.at_level(logging.WARNING, logger="app.worker"):
        make_worker(sf, cfg, client=FakeWallapopClient(pages=[[item("a1")]]))[0]._run_sweeps()

    mensagens = [r.getMessage() for r in caplog.records]
    assert any(
        m.startswith(f"configuracao invalida na varredura completa da busca {azarada};")
        for m in mensagens
    )
    with sf() as s:
        assert s.get(Search, outra).last_full_sweep_at is not None


def test_bloqueio_na_completa_pausa_a_coleta_inteira(sf, cfg):
    azarada, outra = _so_completa(sf)
    make_worker(sf, cfg, client=_Falha(WallapopBlocked("HTTP 429")))[0]._run_sweeps()

    with sf() as s:
        assert s.get(Search, azarada).blocked_until is not None
        assert s.get(Search, outra).last_full_sweep_at is None
        assert limites.coleta_pausada_ate(s) is not None
        assert limites.fator_do_freio(s) == 70


def _vendedor_bloqueado_depois_da_primeira(monkeypatch, client):
    """The seller queue becomes due, and gets blocked, after the first page read."""

    def _bloqueia(*_a):
        raise WallapopBlocked("HTTP 429")

    monkeypatch.setattr(
        "app.worker.segundos_ate_proximo_vendedor",
        lambda _sf: 0 if client.search_calls else None,
    )
    monkeypatch.setattr("app.worker.processar_fila_vendedores", _bloqueia)


@pytest.mark.parametrize("preparar", [_buscas, _so_completa])
def test_vendedor_bloqueado_encerra_a_rodada(sf, cfg, monkeypatch, preparar):
    preparar(sf)
    client = FakeWallapopClient(pages=[[item("a1")]])
    _vendedor_bloqueado_depois_da_primeira(monkeypatch, client)
    make_worker(sf, cfg, client=client)[0]._run_sweeps()

    assert len(client.search_calls) == 1
    with sf() as s:
        assert limites.fator_do_freio(s) == 70


def test_falha_comum_na_fila_de_vendedores_nao_encerra_a_rodada(sf, cfg, monkeypatch):
    _buscas(sf)

    def _explode(_sf):
        raise RuntimeError("banco ocupado")

    monkeypatch.setattr("app.worker.segundos_ate_proximo_vendedor", _explode)
    client = _Falha(WallapopError("timeout"))
    make_worker(sf, cfg, client=client)[0]._run_sweeps()

    assert "outra" in client.palavras


@pytest.mark.parametrize("preparar", [_buscas, _so_completa])
def test_parada_no_meio_interrompe_sem_avaliar_o_feed(sf, cfg, monkeypatch, preparar):
    preparar(sf)
    avaliacoes = []

    class _PedeParada(FakeWallapopClient):
        def search_page(self, params, next_page=None):
            worker.stop_event.set()
            return super().search_page(params, next_page)

    client = _PedeParada(pages=[[item("a1")]])
    worker = make_worker(sf, cfg, client=client, pool=FakePool([]))[0]
    monkeypatch.setattr(worker, "_avaliar_feed_mudo", lambda *a: avaliacoes.append(a))
    monkeypatch.setattr(worker, "_avaliar_bloqueio_geral", lambda *a: avaliacoes.append(a))
    worker._run_sweeps()

    assert len(client.search_calls) == 1
    assert avaliacoes == []
    assert worker.last_loop_at is not None
