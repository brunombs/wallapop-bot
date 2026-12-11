"""Telegram alerts for blocks and for a collection that stopped sweeping."""

from datetime import datetime, timedelta

import pytest

from app import avisos_coleta as av
from app import limites
from app.db import utcnow
from app.models import Notification, Search
from app.settings_store import get_setting, set_setting
from tests.factories import make_search, make_worker
from tests.fakes import FakeWallapopClient


def _ops(sf) -> list[str]:
    with sf() as s:
        return [
            n.text for n in s.query(Notification).filter_by(reason="ops").order_by(Notification.id)
        ]


def _preparar(sf, busca=True):
    with sf() as s:
        set_setting(s, "error_chat_id", "-9")
        if busca:
            make_search(s)
        s.commit()


def _fim_da_pausa(sf):
    with sf() as s:
        set_setting(s, limites.CHAVE_PAUSA_ATE, (utcnow() - timedelta(seconds=1)).isoformat())
        s.query(Search).update({"blocked_until": utcnow() - timedelta(seconds=1)})
        s.commit()


@pytest.mark.parametrize(
    "minutos, esperado", [(0, "0min"), (45, "45min"), (60, "1h"), (90, "1h30"), (605, "10h05")]
)
def test_formata_duracao(minutos, esperado):
    assert av.formatar_duracao(timedelta(minutes=minutos)) == esperado


def test_aviso_de_pausa_traz_fim_em_hora_de_madri_nivel_e_tempo_parado(sf):
    _preparar(sf, busca=False)
    agora = datetime(2026, 12, 11, 15, 0)  # 16:00 in Madrid (winter)
    with sf() as s:
        set_setting(s, av.CHAVE_ULTIMA_OK, (agora - timedelta(hours=1, minutes=30)).isoformat())
        av.avisar_pausa(s, Exception("HTTP 403"), agora + timedelta(minutes=46), 2, agora)
        s.commit()
    assert _ops(sf) == [
        "Wallapop bloqueou (HTTP 403). Coleta pausada ate 16:46 (Madri), "
        "2a pausa seguida, parada ha 1h30"
    ]


def test_pausa_no_teto_de_6_h_continua_avisando_a_cada_pausa(sf, cfg):
    _preparar(sf)
    client = FakeWallapopClient()
    client.raise_blocked = True
    worker, _t = make_worker(sf, cfg, client=client)
    for _ in range(6):
        worker.loop_once()
        _fim_da_pausa(sf)
    textos = _ops(sf)
    assert len(textos) == 6
    assert "6a pausa" in textos[-1]
    with sf() as s:
        assert limites.nivel_da_pausa(s) == 6


def test_nao_diz_que_voltou_se_a_pausa_acabou_mas_nada_deu_certo(sf, cfg):
    """Regression: a false 'back online' was sent while the IP was still blocked."""
    _preparar(sf)
    client = FakeWallapopClient()
    client.raise_blocked = True
    worker, _t = make_worker(sf, cfg, client=client)
    worker.loop_once()
    _fim_da_pausa(sf)
    # Cap exhausted when the pause ends: no sweep runs at all.
    with sf() as s:
        limites.registrar_consumo(s, paginas=100000)
        s.commit()
    worker.loop_once()
    assert not any("voltou" in t for t in _ops(sf))


def test_nao_diz_que_voltou_apos_reinicio_com_ip_ainda_bloqueado(sf, cfg):
    _preparar(sf)
    client = FakeWallapopClient()
    client.raise_blocked = True
    make_worker(sf, cfg, client=client)[0].loop_once()
    _fim_da_pausa(sf)
    reiniciado = make_worker(sf, cfg, client=client)[0]
    reiniciado.loop_once()
    textos = _ops(sf)
    assert len(textos) == 2
    assert not any("voltou" in t for t in textos)
    assert "2a pausa" in textos[1]


def test_diz_que_voltou_so_apos_varredura_que_deu_certo_e_quanto_ficou_parado(sf, cfg):
    _preparar(sf)
    client = FakeWallapopClient(pages=[[]])
    client.raise_blocked = True
    worker, _t = make_worker(sf, cfg, client=client)
    worker.loop_once()
    with sf() as s:
        set_setting(s, av.CHAVE_PARADA_DESDE, (utcnow() - timedelta(hours=2)).isoformat())
        s.commit()
    _fim_da_pausa(sf)
    client.raise_blocked = False
    worker.loop_once()
    textos = _ops(sf)
    assert len(textos) == 2
    assert "voltou a responder" in textos[1]
    assert "parada por 2h" in textos[1]
    with sf() as s:
        assert not get_setting(s, av.CHAVE_PARADA_DESDE)
    # Another clean sweep says nothing more.
    worker.loop_once()
    assert len(_ops(sf)) == 2


def test_teto_de_paginas_nao_avisa_enquanto_a_coleta_esta_pausada(sf, cfg):
    _preparar(sf)
    with sf() as s:
        limites.pausar_coleta(s)
        limites.registrar_consumo(s, paginas=100000)
        s.commit()
    worker, _t = make_worker(sf, cfg)
    worker._run_sweeps()
    assert _ops(sf) == []


def _parada_ha(sf, horas, aviso_ha=None):
    with sf() as s:
        set_setting(s, av.CHAVE_ULTIMA_OK, (utcnow() - timedelta(hours=horas)).isoformat())
        if aviso_ha is not None:
            set_setting(
                s, av.CHAVE_AVISO_PARADA, (utcnow() - timedelta(hours=aviso_ha)).isoformat()
            )
        # Paused, so the loop itself cannot sweep and mask the net.
        limites.pausar_coleta(s)
        s.commit()


def test_rede_de_seguranca_nao_avisa_antes_de_3_h(sf, cfg):
    _preparar(sf)
    _parada_ha(sf, 2.9)
    make_worker(sf, cfg)[0].loop_once()
    assert _ops(sf) == []


def test_rede_de_seguranca_avisa_apos_3_h_e_repete_so_a_cada_6_h(sf, cfg):
    _preparar(sf)
    _parada_ha(sf, 3.5)
    worker, _t = make_worker(sf, cfg)
    worker.loop_once()
    worker.loop_once()
    textos = _ops(sf)
    assert len(textos) == 1
    assert "Nenhuma varredura ha 3h30" in textos[0]
    # A restart inside the 6 h window does not repeat it.
    make_worker(sf, cfg)[0].loop_once()
    assert len(_ops(sf)) == 1
    # 6 h later it is repeated.
    with sf() as s:
        set_setting(
            s, av.CHAVE_AVISO_PARADA, (utcnow() - timedelta(hours=6, minutes=1)).isoformat()
        )
        s.commit()
    worker.loop_once()
    assert len(_ops(sf)) == 2


def test_rede_de_seguranca_avisa_de_volta_quando_normaliza(sf, cfg):
    _preparar(sf)
    _parada_ha(sf, 4, aviso_ha=0.5)
    with sf() as s:
        limites.liberar_pausa(s)
        s.commit()
    worker, _t = make_worker(sf, cfg, client=FakeWallapopClient(pages=[[]]))
    worker.loop_once()
    textos = _ops(sf)
    assert len(textos) == 1
    assert "Varreduras voltaram ao normal" in textos[0]
    assert "paradas por 4h" in textos[0]


def test_rede_de_seguranca_ignora_quando_nao_ha_buscas_ativas(sf, cfg):
    _preparar(sf, busca=False)
    with sf() as s:
        set_setting(s, av.CHAVE_ULTIMA_OK, (utcnow() - timedelta(hours=10)).isoformat())
        s.commit()
    make_worker(sf, cfg)[0].loop_once()
    assert _ops(sf) == []


def test_primeira_execucao_so_comeca_a_contar(sf, cfg):
    _preparar(sf)
    make_worker(sf, cfg, client=FakeWallapopClient(pages=[[]]))[0].loop_once()
    assert _ops(sf) == []
    with sf() as s:
        assert get_setting(s, av.CHAVE_ULTIMA_OK)
