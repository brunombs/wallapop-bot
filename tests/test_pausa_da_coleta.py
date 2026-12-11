"""Global pause after a Wallapop block, and photos through the API's session."""

from datetime import datetime, timedelta

import httpx
import pytest

from app import limites
from app.db import utcnow
from app.models import Notification
from app.settings_store import get_setting, set_setting
from app.wallapop.client import WallapopBlocked, _ImagensDoCdn
from tests.factories import make_listing, make_search, make_worker
from tests.fakes import FakeWallapopClient

AGORA = datetime(2026, 12, 11, 12, 0)
JPEG = b"\xff\xd8\xff\xe0" + b"0" * 1000


def _sem_variacao(_a, _b):
    return 0.0


def test_pausa_cresce_de_30_min_ate_6_h_e_para_ai(sf):
    with sf() as s:
        duracoes = [
            limites.pausar_coleta(s, AGORA, sorteio=_sem_variacao) - AGORA for _ in range(5)
        ]
    assert duracoes == [
        timedelta(minutes=30),
        timedelta(hours=1),
        timedelta(hours=2),
        timedelta(hours=6),
        timedelta(hours=6),
    ]


@pytest.mark.parametrize("sorteio, esperado_s", [(0.05, 1890), (-0.05, 1710)])
def test_pausa_varia_ate_5_por_cento(sf, sorteio, esperado_s):
    pedidos = []

    def sortear(a, b):
        pedidos.append((a, b))
        return sorteio

    with sf() as s:
        ate = limites.pausar_coleta(s, AGORA, sorteio=sortear)
    assert pedidos == [(-0.05, 0.05)]
    assert (ate - AGORA).total_seconds() == pytest.approx(esperado_s)


def test_pausada_ate_so_enquanto_a_pausa_nao_venceu(sf):
    with sf() as s:
        assert limites.coleta_pausada_ate(s, AGORA) is None
        ate = limites.pausar_coleta(s, AGORA, sorteio=_sem_variacao)
        assert limites.coleta_pausada_ate(s, AGORA) == ate
        assert limites.coleta_pausada_ate(s, ate + timedelta(seconds=1)) is None
        set_setting(s, limites.CHAVE_PAUSA_ATE, "lixo")
        assert limites.coleta_pausada_ate(s, AGORA) is None


def test_liberar_pausa_volta_ao_primeiro_degrau(sf):
    with sf() as s:
        limites.pausar_coleta(s, AGORA, sorteio=_sem_variacao)
        limites.pausar_coleta(s, AGORA, sorteio=_sem_variacao)
        limites.liberar_pausa(s)
        assert limites.coleta_pausada_ate(s, AGORA) is None
        ate = limites.pausar_coleta(s, AGORA, sorteio=_sem_variacao)
    assert ate - AGORA == timedelta(minutes=30)


def test_painel_mostra_ate_quando_a_coleta_esta_pausada(sf):
    with sf() as s:
        assert limites.estado_freio(s, AGORA)["pausada_ate"] is None
        ate = limites.pausar_coleta(s, AGORA, sorteio=_sem_variacao)
        assert limites.estado_freio(s, AGORA)["pausada_ate"] == ate.isoformat()


def test_pausada_nao_pede_nada_ao_wallapop_nem_foto(sf, cfg):
    with sf() as s:
        make_search(s)
        limites.pausar_coleta(s)
        s.commit()
    client = FakeWallapopClient(pages=[[]])
    pedidos_ao_cdn = []
    client.cdn = httpx.Client(
        transport=httpx.MockTransport(lambda r: pedidos_ao_cdn.append(r) or httpx.Response(404))
    )
    worker, _t = make_worker(sf, cfg, client=client)
    worker.loop_once(ia=False)
    assert client.search_calls == []
    assert client.seller_calls == []
    assert pedidos_ao_cdn == []


def _alerta_com_foto(s):
    search = make_search(s)
    listing = make_listing(s, search)
    n = Notification(
        listing_id=listing.id,
        search_id=search.id,
        reason="new",
        status="sent",
        sent_at=utcnow(),
        photo_url="https://cdn.wallapop.com/images/x.jpg",
        chat_id="1",
        text="t",
    )
    s.add(n)
    s.commit()
    return n.id


def test_foto_sai_pelo_cliente_do_wallapop(sf, cfg):
    with sf() as s:
        nid = _alerta_com_foto(s)
    client = FakeWallapopClient(pages=[[]])
    client.cdn = httpx.Client(
        transport=httpx.MockTransport(
            lambda r: httpx.Response(200, content=JPEG, headers={"content-type": "image/jpeg"})
        )
    )
    worker, _t = make_worker(sf, cfg, client=client)
    worker.loop_once(ia=False)
    with sf() as s:
        assert s.get(Notification, nid).foto_status == "ok"


def test_cdn_bloqueado_pausa_a_coleta(sf, cfg):
    with sf() as s:
        nid = _alerta_com_foto(s)

    class _CdnBloqueado:
        def get(self, url):
            raise WallapopBlocked("HTTP 403 do CDN do Wallapop")

    client = FakeWallapopClient(pages=[[]])
    client.cdn = _CdnBloqueado()
    worker, _t = make_worker(sf, cfg, client=client)
    worker.loop_once(ia=False)
    with sf() as s:
        assert limites.coleta_pausada_ate(s) is not None
        assert get_setting(s, limites.CHAVE_PAUSA_NIVEL) == "1"
        # not marked as failed: it is retried after the pause
        assert s.get(Notification, nid).foto_status is None


class _Sessao:
    def __init__(self, status=200, erro=None):
        self.status = status
        self.erro = erro
        self.pedidos = []

    def get(self, url, **kw):
        self.pedidos.append((url, kw))
        if self.erro:
            raise self.erro
        return httpx.Response(self.status)


class _Fila:
    def __init__(self):
        self.esperas = 0

    def wait(self):
        self.esperas += 1


def test_imagem_passa_pela_fila_com_cabecalhos_de_navegador():
    sessao, fila = _Sessao(), _Fila()
    _ImagensDoCdn(sessao, fila).get("https://cdn.wallapop.com/x.jpg")
    assert fila.esperas == 1
    _url, kw = sessao.pedidos[0]
    assert kw["headers"]["Accept"].startswith("image/")
    assert kw["allow_redirects"] is False


@pytest.mark.parametrize("status", [403, 429])
def test_imagem_recusada_vira_bloqueio(status):
    with pytest.raises(WallapopBlocked):
        _ImagensDoCdn(_Sessao(status=status), _Fila()).get("https://cdn.wallapop.com/x.jpg")


def test_erro_de_rede_na_imagem_vira_oserror():
    with pytest.raises(OSError):
        _ImagensDoCdn(_Sessao(erro=RuntimeError("timeout")), _Fila()).get(
            "https://cdn.wallapop.com/x.jpg"
        )
