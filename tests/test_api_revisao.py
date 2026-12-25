"""Sent, Silenced and Review pages, export and CLI."""

import json
from datetime import timedelta

from app import fotos, revisao
from app.ai.portao import MOTIVO_FORA_DA_VARIANTE
from app.db import utcnow
from app.models import Notification, Silencio
from tests.factories import make_listing, make_search


def _notif(
    s,
    search,
    listing,
    *,
    status="sent",
    reason="new",
    dias=0,
    texto="<b>iPhone</b> barato &amp; bom",
    **kw,
):
    n = Notification(
        listing_id=listing.id,
        search_id=search.id,
        chat_id="1",
        reason=reason,
        text=texto,
        status=status,
        price_at=listing.price,
        score=80,
        photo_url="https://cdn.wallapop.com/images/x.jpg",
        sent_at=utcnow() - timedelta(days=dias),
        **kw,
    )
    s.add(n)
    s.flush()
    return n


def _sil(s, search, listing, motivo="tela da frente com problema", **kw):
    r = Silencio(
        listing_id=listing.id, search_id=search.id, motivo=motivo, price_at=listing.price, **kw
    )
    s.add(r)
    s.flush()
    return r


def test_enviados_lista_so_enviados_mais_recentes_primeiro(web):
    client, app = web
    with app.state.sf() as s:
        b = make_search(s, name="busca-alfa")
        l1 = make_listing(s, b, title="Antigo", price=111.0)
        l2 = make_listing(s, b, title="Recente", price=222.0)
        l3 = make_listing(s, b, title="Ops")
        l4 = make_listing(s, b, title="Filtrado")
        _notif(s, b, l1, dias=3)
        _notif(s, b, l2, dias=1)
        _notif(s, b, l3, reason="ops")
        _notif(s, b, l4, status="filtered")
        s.commit()
    page = client.get("/enviados")
    assert page.status_code == 200
    t = page.text
    assert t.index("Recente") < t.index("Antigo")
    assert "Ops" not in t and "Filtrado" not in t
    assert "busca-alfa" in t and "222" in t
    assert "https://es.wallapop.com/item/" in t


def test_comentario_grava_edita_e_limpa(web):
    client, app = web
    with app.state.sf() as s:
        b = make_search(s)
        n = _notif(s, b, make_listing(s, b))
        s.commit()
        nid = n.id
    url = f"/enviados/{nid}/comentario"
    r = client.post(
        url,
        data={"comentario": "  bom achado  ", "volta": "/enviados?busca=1"},
        follow_redirects=False,
    )
    assert r.status_code == 303
    assert r.headers["location"].startswith("/enviados?busca=1&msg=")
    with app.state.sf() as s:
        n = s.get(Notification, nid)
        assert n.comentario == "bom achado" and n.comentado_em is not None
    client.post(url, data={"comentario": "outro", "volta": "/enviados"})
    with app.state.sf() as s:
        assert s.get(Notification, nid).comentario == "outro"
    client.post(url, data={"comentario": "   ", "volta": "/enviados"})
    with app.state.sf() as s:
        n = s.get(Notification, nid)
        assert n.comentario is None and n.comentado_em is None


def test_filtro_comentado_e_por_busca(web):
    client, app = web
    with app.state.sf() as s:
        b1 = make_search(s, name="b-um")
        b2 = make_search(s, name="b-dois")
        _notif(s, b1, make_listing(s, b1, title="Com nota"), comentario="x")
        _notif(s, b1, make_listing(s, b1, title="Sem nota"))
        _notif(s, b2, make_listing(s, b2, title="Outra busca"))
        s.commit()
        b1id = b1.id
    t = client.get("/enviados?comentario=com").text
    assert "Com nota" in t and "Sem nota" not in t
    t = client.get("/enviados?comentario=sem").text
    assert "Sem nota" in t and "Com nota" not in t
    t = client.get(f"/enviados?busca={b1id}").text
    assert "Outra busca" not in t and "Sem nota" in t


def test_volta_externa_e_ignorada(web):
    client, app = web
    with app.state.sf() as s:
        b = make_search(s)
        n = _notif(s, b, make_listing(s, b))
        s.commit()
        nid = n.id
    r = client.post(
        f"/enviados/{nid}/comentario",
        data={"comentario": "a", "volta": "https://x"},
        follow_redirects=False,
    )
    assert r.headers["location"].startswith("/enviados?msg=")


def test_foto_servida_do_arquivo(web, cfg):
    client, app = web
    with app.state.sf() as s:
        b = make_search(s)
        n = _notif(s, b, make_listing(s, b), foto_status="ok")
        s.commit()
        nid = n.id
    caminho = fotos.caminho_da_foto(cfg, nid)
    caminho.parent.mkdir(parents=True, exist_ok=True)
    caminho.write_bytes(b"\xff\xd8jpegfake")
    r = client.get(f"/enviados/{nid}/foto", follow_redirects=False)
    assert r.status_code == 200
    assert r.headers["content-type"] == "image/jpeg"
    assert r.content == b"\xff\xd8jpegfake"
    assert r.headers["cache-control"] == "private, max-age=86400"

    etag = r.headers["etag"]
    for enviado in (etag, f'"outro", W/{etag}'):
        r = client.get(f"/enviados/{nid}/foto", headers={"If-None-Match": enviado})
        assert r.status_code == 304 and r.content == b""
        assert r.headers["etag"] == etag
        assert r.headers["cache-control"] == "private, max-age=86400"

    # Another photo under the same id must not be answered with 304.
    caminho.write_bytes(b"\xff\xd8outra foto, maior")
    r = client.get(f"/enviados/{nid}/foto", headers={"If-None-Match": etag})
    assert r.status_code == 200 and r.content == b"\xff\xd8outra foto, maior"


def test_foto_sem_arquivo_redireciona_para_o_cdn(web):
    client, app = web
    with app.state.sf() as s:
        b = make_search(s)
        n = _notif(s, b, make_listing(s, b))
        n2 = _notif(s, b, make_listing(s, b))
        n2.photo_url = "https://evil.example/x.jpg"
        s.commit()
        nid, nid2 = n.id, n2.id
    r = client.get(f"/enviados/{nid}/foto", follow_redirects=False)
    assert r.status_code == 302
    assert r.headers["location"] == "https://cdn.wallapop.com/images/x.jpg"
    # The download may still arrive, so a missing photo is never kept.
    assert "cache-control" not in r.headers
    r = client.get(f"/enviados/{nid2}/foto", follow_redirects=False)
    assert r.status_code == 404 and "cache-control" not in r.headers
    assert client.get("/enviados/99999/foto").status_code == 404


def test_calados_esconde_par_que_alertou_e_variante_por_padrao(web):
    client, app = web
    with app.state.sf() as s:
        b = make_search(s, name="b-cal")
        la = make_listing(s, b, title="Anuncio A")
        lb = make_listing(s, b, title="Anuncio B")
        lc = make_listing(s, b, title="Anuncio C")
        _sil(s, b, la)
        _sil(s, b, lb, motivo=MOTIVO_FORA_DA_VARIANTE)
        _sil(s, b, lc)
        _notif(s, b, lc)
        s.commit()
    t = client.get("/calados").text
    assert "Anuncio A" in t
    assert "Anuncio B" not in t and "Anuncio C" not in t
    t = client.get("/calados?variante=1").text
    assert "Anuncio A" in t and "Anuncio B" in t and "Anuncio C" not in t


def test_calados_marca_devia_avisar_e_comenta(web):
    client, app = web
    with app.state.sf() as s:
        b = make_search(s)
        la = make_listing(s, b, title="Anuncio A")
        lb = make_listing(s, b, title="Anuncio B")
        sa = _sil(s, b, la)
        _sil(s, b, lb)
        s.commit()
        sid = sa.id
    r = client.post(
        f"/calados/{sid}",
        data={"comentario": " era bom ", "devia_avisar": "1", "volta": "/calados"},
        follow_redirects=False,
    )
    assert r.status_code == 303
    with app.state.sf() as s:
        x = s.get(Silencio, sid)
        assert x.comentario == "era bom" and x.devia_avisar is True
        assert x.comentado_em is not None
    t = client.get("/calados?marca=devia").text
    assert "Anuncio A" in t and "Anuncio B" not in t
    client.post(f"/calados/{sid}", data={"comentario": "", "volta": "/calados"})
    with app.state.sf() as s:
        x = s.get(Silencio, sid)
        assert x.comentario is None and x.devia_avisar is None


def test_relatorio_conta_por_busca(web):
    client, app = web
    with app.state.sf() as s:
        b = make_search(s, name="busca-relatorio")
        for i in range(3):
            _notif(
                s,
                b,
                make_listing(s, b),
                comentario="ok" if i == 0 else None,
                motivo="preco abaixo do teto",
            )
        _sil(s, b, make_listing(s, b), devia_avisar=True)
        _sil(s, b, make_listing(s, b))
        s.commit()
    with app.state.sf() as s:
        linhas = revisao.resumo_por_busca(s, 30)
    linha = next(x for x in linhas if x["nome"] == "busca-relatorio")
    assert (linha["enviados"], linha["comentados"], linha["calados"], linha["devia_avisar"]) == (
        3,
        1,
        2,
        1,
    )
    page = client.get("/revisao")
    assert page.status_code == 200
    assert "busca-relatorio" in page.text
    assert "preco abaixo do teto" in page.text


def test_export_em_json_traz_os_alertas_e_os_silencios(web):
    client, app = web
    with app.state.sf() as s:
        b = make_search(s, name="b-exp", teto_eur=300)
        l1 = make_listing(s, b, title="Com texto", description="desc aqui")
        _notif(s, b, l1)
        _notif(s, b, make_listing(s, b), comentario="bom")
        _sil(s, b, make_listing(s, b), devia_avisar=True)
        _sil(s, b, make_listing(s, b), comentario="so nota")
        _sil(s, b, make_listing(s, b))
        _sil(s, b, make_listing(s, b))
        s.commit()
    r = client.get("/revisao/export.json?dias=60")
    assert r.status_code == 200
    assert "attachment" in r.headers["content-disposition"]
    d = r.json()
    assert set(d) == {
        "gerado_em",
        "dias",
        "buscas",
        "enviados",
        "calados_marcados",
        "calados_resumo",
    }
    assert d["buscas"][0]["teto_eur"] == 300
    assert len(d["enviados"]) == 2
    e = next(x for x in d["enviados"] if x["titulo"] == "Com texto")
    assert "<b>" not in e["texto"] and "&amp;" not in e["texto"]
    assert "iPhone barato & bom" in e["texto"]
    assert e["descricao"] == "desc aqui"
    # no comment = not reviewed, never a hit
    assert e["comentario"] is None and e["revisao"] == "nao revisado"
    c = next(x for x in d["enviados"] if x["comentario"] == "bom")
    assert c["revisao"] == "comentado"
    assert len(d["calados_marcados"]) == 2
    assert sum(x["n"] for x in d["calados_resumo"]) == 2


def test_exportar_filtra_por_busca(web):
    _client, app = web
    with app.state.sf() as s:
        b1 = make_search(s)
        b2 = make_search(s)
        _notif(s, b1, make_listing(s, b1))
        _notif(s, b2, make_listing(s, b2))
        s.commit()
        b1id = b1.id
    with app.state.sf() as s:
        d = revisao.exportar(s, dias=60, search_id=b1id)
    assert len(d["enviados"]) == 1 and len(d["buscas"]) == 1


def test_cli_imprime_o_export(web, cfg, capsys):
    _client, app = web
    with app.state.sf() as s:
        b = make_search(s)
        _notif(s, b, make_listing(s, b))
        s.commit()
    assert revisao.main(["--dias", "60"], cfg=cfg) == 0
    d = json.loads(capsys.readouterr().out)
    assert len(d["enviados"]) == 1


def test_rotas_da_tela_antiga_de_revisao_nao_existem_mais(web):
    client, _app = web
    r = client.get("/listings/review", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].startswith("/listings?")
    assert client.post("/listings/x/evaluate").status_code in (404, 405)
    t = client.get("/enviados").text
    nav = t[t.index('<nav class="subnav"') :]
    nav = nav[: nav.index("</nav>")]
    assert 'href="/enviados"' in nav and 'href="/calados"' in nav
    assert "Avaliar" not in t
