"""Review page: Sent, Silenced and Summary.

Filter defaults, POST JSON, shortcuts, Summary and an unchanged export.
"""

import json
from datetime import datetime
from pathlib import Path

from app import revisao
from app.db import utcnow
from app.models import Notification, Silencio
from tests.factories import make_listing, make_search
from tests.test_api_revisao import _notif, _sil

JSON = {"Accept": "application/json"}


def _dois_alertas(web):
    client, app = web
    with app.state.sf() as s:
        b = make_search(s, name="b-rev")
        _notif(s, b, make_listing(s, b, title="Alerta pendente"))
        _notif(s, b, make_listing(s, b, title="Alerta feito"), comentario="ok")
        s.commit()
    return client, app


def test_enviados_abre_em_nao_revisados(web):
    client, _app = _dois_alertas(web)
    t = client.get("/enviados").text
    assert "Alerta pendente" in t and "Alerta feito" not in t
    assert '<option value="sem" selected>' in t
    t = client.get("/enviados?comentario=todos").text
    assert "Alerta pendente" in t and "Alerta feito" in t
    t = client.get("/enviados?comentario=com").text
    assert "Alerta feito" in t and "Alerta pendente" not in t


def test_calados_abre_em_sem_revisao(web):
    client, app = web
    with app.state.sf() as s:
        b = make_search(s)
        _sil(s, b, make_listing(s, b, title="Calado novo"))
        _sil(s, b, make_listing(s, b, title="Calado visto"), comentario="certo")
        s.commit()
    t = client.get("/calados").text
    assert "Calado novo" in t and "Calado visto" not in t
    t = client.get("/calados?marca=todos").text
    assert "Calado novo" in t and "Calado visto" in t


def test_calados_lista_motivos_como_links_com_contagem(web):
    client, app = web
    with app.state.sf() as s:
        b = make_search(s)
        for _ in range(2):
            _sil(s, b, make_listing(s, b), motivo="tela trocada")
        _sil(s, b, make_listing(s, b), motivo="conta nova")
        s.commit()
    t = client.get("/calados").text
    assert "/calados?motivo=tela%20trocada&amp;marca=todos" in t
    assert 'class="r-qtd"> 2</span>' in t
    # the exact reason field and the variant live in "Mais filtros"
    assert "Mais filtros" in t and 'name="motivo"' in t
    t = client.get("/calados?motivo=tela%20trocada&marca=todos").text
    assert 'aria-current="true"' in t


def test_atalhos_e_estrutura_do_cartao(web):
    client, _app = _dois_alertas(web)
    t = client.get("/enviados?comentario=todos").text
    for atalho in (
        "bom negócio",
        "preço não compensa",
        "modelo errado",
        "tem defeito",
        "não é o produto",
    ):
        assert f'data-atalho="{atalho}"' in t
    assert "Detalhes" in t and 'role="status"' in t
    assert 'rel="noopener"' in t and "Salvar" in t
    # Export lives in the Summary, not at the top of the pages
    assert "/revisao/export.json" not in t


def test_aba_calados_oferece_os_atalhos_de_resposta(web):
    client, app = web
    with app.state.sf() as s:
        b = make_search(s)
        _sil(s, b, make_listing(s, b))
        s.commit()
    t = client.get("/calados").text
    assert 'data-atalho="certo calar"' in t and 'data-atalho="devia avisar"' in t
    assert 'name="devia_avisar"' in t


def test_cartao_renderiza_sem_anuncio_e_sem_foto(web):
    client, app = web
    with app.state.sf() as s:
        b = make_search(s)
        lst = make_listing(s, b, title="Sem foto")
        lst.image_url = None
        s.add(
            Notification(
                listing_id=None,
                search_id=b.id,
                chat_id="1",
                reason="new",
                text="sem anuncio",
                status="sent",
                sent_at=utcnow(),
            )
        )
        _sil(s, b, lst)
        s.commit()
    r = client.get("/enviados")
    assert r.status_code == 200 and "Anúncio removido" in r.text
    t = client.get("/calados").text
    assert "Sem foto" in t and 'class="r-foto vazia"' in t


def test_comentario_json_ok_e_invalida_o_menu(web):
    client, app = _dois_alertas(web)
    with app.state.sf() as s:
        nid = s.query(Notification).filter(Notification.comentario.is_(None)).one().id
    # the menu caches for 15 s: the first page fills the cache with "1"
    assert '<span class="conta">1</span>' in client.get("/enviados").text
    r = client.post(
        f"/enviados/{nid}/comentario",
        data={"comentario": " bom ", "volta": "/enviados"},
        headers=JSON,
    )
    assert r.status_code == 200
    j = r.json()
    assert j["ok"] is True and j["id"] == nid and j["comentario"] == "bom"
    assert j["revisado"] is True and j["sem_revisao"] == 0
    # cache invalidated: the next page comes without the number
    assert 'class="conta"' not in client.get("/enviados?comentario=todos").text
    r = client.post(f"/enviados/{nid}/comentario", data={"comentario": ""}, headers=JSON)
    assert r.json()["revisado"] is False and r.json()["sem_revisao"] == 1


def test_json_de_erro_e_caminho_sem_json_intacto(web):
    client, _app = web
    r = client.post("/enviados/999/comentario", data={"comentario": "x"}, headers=JSON)
    assert r.status_code == 404 and r.json()["ok"] is False
    assert r.json()["msg"].startswith("Erro")
    r = client.post("/enviados/999/comentario", data={"comentario": "x"}, follow_redirects=False)
    assert r.status_code == 303 and "msg=Erro" in r.headers["location"]
    r = client.post("/calados/999", data={"comentario": "x"}, headers=JSON)
    assert r.status_code == 404 and r.json()["ok"] is False


def test_comentario_sem_json_preserva_volta_com_ancora(web):
    client, app = _dois_alertas(web)
    with app.state.sf() as s:
        nid = s.query(Notification).first().id
    r = client.post(
        f"/enviados/{nid}/comentario",
        data={"comentario": "a", "volta": f"/enviados?busca=1&comentario=sem#n{nid}"},
        follow_redirects=False,
    )
    assert r.status_code == 303
    # the notice stays in the query (the server reads it); the anchor goes last
    loc = r.headers["location"]
    assert loc.startswith("/enviados?busca=1&comentario=sem&msg=")
    assert loc.endswith(f"#n{nid}")


def test_calado_json_marca_devia_avisar(web):
    client, app = web
    with app.state.sf() as s:
        b = make_search(s)
        sid = _sil(s, b, make_listing(s, b)).id
        s.commit()
    r = client.post(
        f"/calados/{sid}", data={"comentario": "devia avisar", "devia_avisar": "1"}, headers=JSON
    )
    j = r.json()
    assert r.status_code == 200 and j["ok"] and j["devia_avisar"] is True
    assert j["revisado"] is True and j["comentario"] == "devia avisar"
    r = client.post(f"/calados/{sid}", data={"comentario": ""}, headers=JSON)
    assert r.json()["revisado"] is False and r.json()["devia_avisar"] is False
    with app.state.sf() as s:
        x = s.get(Silencio, sid)
        assert x.comentario is None and x.devia_avisar is None


def test_resumo_tem_tres_numeros_e_exportar(web):
    client, app = web
    with app.state.sf() as s:
        b = make_search(s, name="b-res")
        _notif(s, b, make_listing(s, b))
        _notif(s, b, make_listing(s, b))
        _notif(s, b, make_listing(s, b), comentario="x")
        _sil(s, b, make_listing(s, b), devia_avisar=True)
        s.commit()
    with app.state.sf() as s:
        assert revisao.totais_do_resumo(s, 30) == {
            "enviados": 3,
            "nao_revisados": 2,
            "devia_avisar": 1,
        }
    t = client.get("/revisao").text
    for rotulo in ("alertas enviados", "não revisados", "devia avisar"):
        assert rotulo in t
    assert t.count('class="r-n"') == 3
    assert "/revisao/export.json?dias=60" in t
    assert "<details" in t and "Fotos guardadas" in t


# ------------------------------------------------- unchanged export (before x after)


def _dados_fixos(app):
    """Data with fixed dates and predictable ids for the reference export."""
    with app.state.sf() as s:
        b = make_search(s, name="b-ref", teto_eur=300)
        l1 = make_listing(
            s, b, id="ref1", title="Um", price=100.0, description="d1", web_url="https://x/ref1"
        )
        l2 = make_listing(s, b, id="ref2", title="Dois", price=200.0, web_url="https://x/ref2")
        n1 = _notif(s, b, l1, motivo="preco abaixo do teto")
        n2 = _notif(s, b, l2, comentario="bom negocio")
        n1.sent_at = datetime(2026, 12, 1, 10, 0)
        n2.sent_at = datetime(2026, 12, 2, 10, 0)
        n2.comentado_em = datetime(2026, 12, 3, 9, 0)
        x1 = _sil(
            s,
            b,
            make_listing(s, b, id="ref3", title="Tres", web_url="https://x/ref3"),
            devia_avisar=True,
            comentario="devia",
        )
        x1.atualizado_em = datetime(2026, 12, 4, 8, 0)
        x1.comentado_em = datetime(2026, 12, 4, 9, 0)
        s.commit()
        return n1.id, x1.id


def _export(app):
    with app.state.sf() as s:
        d = json.loads(json.dumps(revisao.exportar(s, dias=36500), default=str))
    d.pop("gerado_em")
    return d


def test_export_dos_mesmos_dados_e_identico_ao_arquivo_de_referencia(web):
    _client, app = web
    _dados_fixos(app)
    ref = Path(__file__).parent / "fixtures" / "revisao_export_esperado.json"
    assert _export(app) == json.loads(ref.read_text())


def test_comentar_por_json_grava_igual_ao_formulario(web):
    client, app = web
    n1, sid = _dados_fixos(app)

    def estado():
        d = _export(app)
        for item in d["enviados"] + d["calados_marcados"]:
            item.pop("comentado_em")  # write-time clock
        return d

    corpo_e = {"comentario": "meu comentario", "volta": "/enviados"}
    corpo_c = {"comentario": "outro", "devia_avisar": "1", "volta": "/calados"}
    client.post(f"/enviados/{n1}/comentario", data=corpo_e)
    client.post(f"/calados/{sid}", data=corpo_c)
    por_form = estado()
    client.post(f"/enviados/{n1}/comentario", data={"comentario": ""})
    client.post(f"/calados/{sid}", data={"comentario": ""})
    client.post(f"/enviados/{n1}/comentario", data=corpo_e, headers=JSON)
    client.post(f"/calados/{sid}", data=corpo_c, headers=JSON)
    assert estado() == por_form
