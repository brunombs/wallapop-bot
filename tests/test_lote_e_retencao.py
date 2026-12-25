"""Micro-batching window, recent sample cap, skipped retention and access log filter."""

from __future__ import annotations

import logging
from dataclasses import replace
from datetime import timedelta

import pytest

from app.ai.score import reference_prices
from app.api.comum import _numero
from app.api.main import _IgnorarHealth
from app.api.rotas_local import _teto_do_form
from app.db import utcnow
from app.models import Analysis, Listing
from app.retencao import aplicar_retencao_pulados
from app.worker import Worker
from tests.factories import make_listing, make_search
from tests.fakes import FakePool, FakeWallapopClient


def test_lote_de_ia_espera_janela_curta_e_dispara_quando_enche_ou_vence(sf, cfg):
    cfg_lote = replace(cfg, ai_batch_size=3)
    worker = Worker(sf, cfg_lote, FakeWallapopClient(), FakePool([]), ia_separada=True)
    agora = utcnow()
    with sf() as s:
        busca = make_search(s)
        l1 = make_listing(s, busca, detail_fetched=True)
        a1 = Analysis(listing_id=l1.id, trigger="new", status="pending", created_at=agora)
        s.add(a1)
        s.commit()

    # Single recent listing waits for peers in the window, while a collection runs.
    worker.coletando.set()
    assert worker._lote_pronto(25.0) is False

    # Reaching the batch cap dispatches immediately.
    with sf() as s:
        busca = s.query(type(busca)).one()
        for _ in range(2):
            lst = make_listing(s, busca, detail_fetched=True)
            s.add(Analysis(listing_id=lst.id, trigger="new", status="pending", created_at=agora))
        s.commit()
    assert worker._lote_pronto(25.0) is True

    # An older single listing also dispatches once the window expires.
    with sf() as s:
        for a in s.query(Analysis).all()[1:]:
            s.delete(a)
        primeiro = s.query(Analysis).one()
        primeiro.created_at = agora - timedelta(seconds=30)
        s.commit()
    assert worker._lote_pronto(25.0) is True


def test_mediana_limita_amostra_aos_anuncios_mais_recentes(sf, cfg):
    agora = utcnow()
    with sf() as s:
        busca = make_search(s)
        for dias, preco in [(40, 200.0), (30, 210.0), (10, 400.0), (5, 420.0), (1, 440.0)]:
            lst = make_listing(
                s, busca, price=preco, first_seen_at=agora - timedelta(days=dias), status="active"
            )
            s.add(
                Analysis(
                    listing_id=lst.id,
                    trigger="new",
                    status="done",
                    profile_key="iphone",
                    is_product=True,
                    variant_key="iphone_15_pro_256",
                    condition="bom",
                )
            )
        s.commit()
        cfg_cap = replace(cfg, ref_max_samples=3)
        precos = reference_prices(
            s, cfg_cap, "iphone_15_pro_256", Analysis.variant_key, "outro", "iphone", ("bom",)
        )
    assert sorted(precos) == [400.0, 420.0, 440.0]


def test_retencao_apaga_pulados_inativos_cedo_sem_tocar_aceitos_nem_ativos(sf, cfg):
    agora = utcnow()
    with sf() as s:
        busca = make_search(s)
        pulado_velho = make_listing(
            s,
            busca,
            id="pul-velho",
            status="gone",
            first_seen_at=agora - timedelta(days=20),
            last_seen_at=agora - timedelta(days=20),
        )
        s.add(
            Analysis(listing_id=pulado_velho.id, trigger="new", status="skipped", is_product=False)
        )

        pulado_ativo = make_listing(
            s,
            busca,
            id="pul-ativo",
            status="active",
            first_seen_at=agora - timedelta(days=20),
            last_seen_at=agora - timedelta(days=20),
        )
        s.add(
            Analysis(listing_id=pulado_ativo.id, trigger="new", status="skipped", is_product=False)
        )

        aceito_velho = make_listing(
            s,
            busca,
            id="ace-velho",
            status="gone",
            first_seen_at=agora - timedelta(days=20),
            last_seen_at=agora - timedelta(days=20),
        )
        s.add(Analysis(listing_id=aceito_velho.id, trigger="new", status="done", is_product=True))
        s.commit()

        apagados = aplicar_retencao_pulados(s, replace(cfg, retencao_pulados_dias=14))
        assert apagados == 1
        assert s.get(Listing, "pul-velho") is None
        assert s.get(Listing, "pul-ativo") is not None
        assert s.get(Listing, "ace-velho") is not None


def test_filtro_de_log_ignora_apenas_health_200():
    f = _IgnorarHealth()
    ok = logging.LogRecord(
        "uvicorn.access", logging.INFO, "", 0, '127.0.0.1 - "GET /health HTTP/1.1" 200 OK', (), None
    )
    erro = logging.LogRecord(
        "uvicorn.access", logging.INFO, "", 0, '127.0.0.1 - "GET /health HTTP/1.1" 500', (), None
    )
    outra = logging.LogRecord(
        "uvicorn.access",
        logging.INFO,
        "",
        0,
        '127.0.0.1 - "GET /searches HTTP/1.1" 200 OK',
        (),
        None,
    )
    assert f.filter(ok) is False
    assert f.filter(erro) is True
    assert f.filter(outra) is True


def test_validacao_recusa_inf_e_nan():
    with pytest.raises(ValueError):
        _teto_do_form("inf")
    with pytest.raises(ValueError):
        _numero("nan", float, "lat", -90, 90)
    with pytest.raises(ValueError):
        _numero("inf", float, "lat", -90, 90)
