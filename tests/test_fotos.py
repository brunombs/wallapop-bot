"""Photo of a sent alert: download from the CDN and clean up (app/fotos.py)."""

import os
from datetime import timedelta

import httpx

from app import fotos
from app.db import utcnow
from app.models import Notification
from tests.factories import make_listing, make_search
from tests.test_worker import _worker

JPEG = b"\xff\xd8\xff\xe0" + b"0" * 1000
URL = "https://cdn.wallapop.com/images/x.jpg?pictureSize=W640"


def _sent(s, **kw):
    search = make_search(s)
    listing = make_listing(s, search)
    dados = dict(
        listing_id=listing.id,
        search_id=search.id,
        reason="new",
        status="sent",
        sent_at=utcnow(),
        photo_url=URL,
        chat_id="1",
        text="t",
    )
    dados.update(kw)
    n = Notification(**dados)
    s.add(n)
    s.commit()
    return n.id


def _cliente(handler):
    return httpx.Client(transport=httpx.MockTransport(handler))


def _ok(request):
    return httpx.Response(200, content=JPEG, headers={"content-type": "image/jpeg"})


def _status(sf, nid):
    with sf() as s:
        return s.get(Notification, nid).foto_status


def test_baixa_a_foto_do_alerta_enviado(sf, cfg):
    with sf() as s:
        nid = _sent(s)
    assert fotos.baixar_pendentes(sf, cfg, _cliente(_ok)) == 1
    assert fotos.caminho_da_foto(cfg, nid).read_bytes() == JPEG
    assert _status(sf, nid) == "ok"


def test_host_fora_do_cdn_nao_faz_requisicao(sf, cfg):
    chamadas = []

    def handler(req):
        chamadas.append(req)
        return _ok(req)

    with sf() as s:
        nid = _sent(s, photo_url="https://evil.example.com/x.jpg")
    assert fotos.baixar_pendentes(sf, cfg, _cliente(handler)) == 0
    assert chamadas == []
    assert _status(sf, nid) == "falhou"


def test_resposta_grande_demais_falha_sem_arquivo(sf, cfg):
    def handler(req):
        corpo = b"\xff\xd8\xff" + b"0" * fotos.MAX_BYTES
        return httpx.Response(200, content=corpo, headers={"content-type": "image/jpeg"})

    with sf() as s:
        nid = _sent(s)
    fotos.baixar_pendentes(sf, cfg, _cliente(handler))
    assert _status(sf, nid) == "falhou"
    pasta = fotos.pasta_de_fotos(cfg)
    assert not pasta.exists() or list(pasta.iterdir()) == []


def test_resposta_que_nao_e_jpeg_marca_a_foto_como_falhou(sf, cfg):
    with sf() as s:
        a = _sent(s)
        b = _sent(s)
        c = _sent(s)

    def html(req):
        return httpx.Response(200, content=JPEG, headers={"content-type": "text/html"})

    fotos.baixar_pendentes(sf, cfg, _cliente(html), limite=1)
    assert [_status(sf, i) for i in (a, b, c)].count("falhou") == 1
    fotos.baixar_pendentes(sf, cfg, _cliente(lambda r: httpx.Response(404)), limite=5)
    assert {_status(sf, i) for i in (a, b, c)} == {"falhou"}

    # right content-type, but the body lacks the JPEG signature
    with sf() as s:
        d = _sent(s)
    fotos.baixar_pendentes(
        sf,
        cfg,
        _cliente(
            lambda r: httpx.Response(200, content=b"<html>", headers={"content-type": "image/jpeg"})
        ),
    )
    assert _status(sf, d) == "falhou"


def test_erro_de_rede_marca_a_foto_como_falhou(sf, cfg):
    def handler(req):
        raise httpx.ConnectError("sem rede")

    with sf() as s:
        nid = _sent(s)
    assert fotos.baixar_pendentes(sf, cfg, _cliente(handler)) == 0
    assert _status(sf, nid) == "falhou"


def test_so_baixa_foto_de_alerta_enviado_recente_e_sem_tentativa(sf, cfg):
    chamadas = []

    def handler(req):
        chamadas.append(req)
        return _ok(req)

    with sf() as s:
        _sent(s, status="pending", sent_at=None)
        _sent(s, reason="ops")
        _sent(s, status="filtered")
        _sent(s, sent_at=utcnow() - timedelta(days=3))
        _sent(s, foto_status="ok")
        _sent(s, photo_url=None)
        elegiveis = [_sent(s) for _ in range(3)]
    assert fotos.baixar_pendentes(sf, cfg, _cliente(handler), limite=2) == 2
    assert len(chamadas) == 2
    assert [_status(sf, i) for i in elegiveis].count("ok") == 2


def test_limpeza_apaga_velha_sem_comentario_e_guarda_comentada(sf, cfg):
    with sf() as s:
        velha = _sent(s, sent_at=utcnow() - timedelta(days=61), foto_status="ok")
        comentada = _sent(
            s, sent_at=utcnow() - timedelta(days=61), foto_status="ok", comentario="bom"
        )
        nova = _sent(s, sent_at=utcnow() - timedelta(days=10), foto_status="ok")
    for i in (velha, comentada, nova):
        c = fotos.caminho_da_foto(cfg, i)
        c.parent.mkdir(parents=True, exist_ok=True)
        c.write_bytes(JPEG)
    fotos.limpar_fotos(sf, cfg)
    assert not fotos.caminho_da_foto(cfg, velha).exists()
    assert fotos.caminho_da_foto(cfg, comentada).exists()
    assert fotos.caminho_da_foto(cfg, nova).exists()
    assert _status(sf, velha) == "apagada"
    assert _status(sf, comentada) == "ok"


def test_limpeza_apaga_orfao_e_tmp_velho(sf, cfg):
    pasta = fotos.pasta_de_fotos(cfg)
    pasta.mkdir(parents=True)
    (pasta / "999.jpg").write_bytes(JPEG)
    (pasta / "abc.jpg").write_bytes(JPEG)
    velho = pasta / "5.tmp"
    velho.write_bytes(b"x")
    antigo = (utcnow() - timedelta(hours=3)).timestamp()
    os.utime(velho, (antigo, antigo))
    (pasta / "6.tmp").write_bytes(b"x")
    assert fotos.limpar_fotos(sf, cfg) == 3
    assert sorted(p.name for p in pasta.iterdir()) == ["6.tmp"]


def test_limpeza_de_fotos_nao_repete_antes_de_24h(sf, cfg):
    pasta = fotos.pasta_de_fotos(cfg)
    pasta.mkdir(parents=True)
    fotos.limpar_fotos(sf, cfg)
    (pasta / "999.jpg").write_bytes(JPEG)
    assert fotos.limpar_fotos(sf, cfg) == 0
    assert (pasta / "999.jpg").exists()


def test_worker_baixa_foto_na_manutencao(sf, cfg, monkeypatch):
    chamadas = []
    monkeypatch.setattr(fotos, "baixar_pendentes", lambda *a, **k: chamadas.append(1) or 0)
    worker, _t = _worker(sf, cfg)
    worker.loop_once(ia=False)
    assert chamadas == [1]

    def explode(*a, **k):
        raise RuntimeError("boom")

    monkeypatch.setattr(fotos, "baixar_pendentes", explode)
    worker.loop_once(ia=False)  # must not break


def test_conftest_bloqueia_a_rede():
    cli = fotos.cliente_padrao()
    assert cli.get("https://cdn.wallapop.com/x.jpg").status_code == 404
