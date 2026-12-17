"""Panel menu: tabs, health and the Review count."""

import re
from datetime import timedelta
from types import SimpleNamespace

import pytest

from app import limites
from app.api import menu
from app.db import utcnow
from app.models import Analysis, Notification
from tests.factories import make_listing, make_search


@pytest.fixture(autouse=True)
def _sem_cache(monkeypatch):
    """Every call recomputes, except in tests that move the clock."""
    t = {"agora": 1000.0}
    monkeypatch.setattr(menu, "_relogio", lambda: t["agora"])
    return t


@pytest.fixture(autouse=True)
def _configuracao_completa(monkeypatch):
    """Health tests start from a complete setup; one test removes it."""
    monkeypatch.setattr(menu.assistente, "faltando", lambda _s, _cfg: [])


def _resumo(app):
    app.state.menu_cache = None
    req = SimpleNamespace(app=app)
    return menu.resumo_do_menu(req)


def _notif(s, search, listing, *, status="sent", dias=0, comentario=None):
    n = Notification(
        listing_id=listing.id,
        search_id=search.id,
        chat_id="1",
        reason="new",
        text="x",
        status=status,
        price_at=1.0,
        score=80,
        comentario=comentario,
        sent_at=utcnow() - timedelta(days=dias),
    )
    s.add(n)
    s.flush()
    return n


class _Laco:
    def __init__(self, batida, vivo=True):
        self.last_loop_at = batida
        self.last_beat_at = batida
        self._vivo = vivo

    def is_alive(self):
        return self._vivo


def _nav(html):
    return re.search(r'<nav class="tabs".*?</nav>', html, re.S).group(0)


# ------------------------------------------------------------------ tabs


def test_menu_tem_as_quatro_abas_e_nada_de_fonte_externa(web):
    client, _app = web
    html = client.get("/searches").text
    nav = _nav(html)
    for href, rotulo in (
        ("/searches", "Buscas"),
        ("/listings", "Anúncios"),
        ("/enviados", "Revisar"),
        ("/system", "Sistema"),
    ):
        assert f'href="{href}"' in nav and rotulo in nav
    assert nav.count("<a ") == 4
    assert "fonts.googleapis" not in html and "fonts.gstatic" not in html
    assert 'href="#conteudo"' in html and 'id="conteudo"' in html


@pytest.mark.parametrize(
    "rota,href",
    [
        ("/searches", "/searches"),
        ("/listings", "/listings"),
        ("/enviados", "/enviados"),
        ("/calados", "/enviados"),
        ("/revisao", "/enviados"),
        ("/system", "/system"),
        ("/status", "/system"),
    ],
)
def test_aba_ativa_por_rota(web, rota, href):
    client, _app = web
    nav = _nav(client.get(rota).text)
    ativos = re.findall(r'<a href="([^"]+)"[^>]*aria-current="page"', nav)
    assert ativos == [href]


def test_subnav_de_revisar_e_sistema_sem_link_de_status(web):
    client, _app = web
    for rota, aba in (("/enviados", "Enviados"), ("/calados", "Calados"), ("/revisao", "Resumo")):
        t = client.get(rota).text
        sub = t[t.index('<nav class="subnav"') :]
        assert re.search(rf'aria-current="page">{aba}</a>', sub)
    assert "Status detalhado" not in client.get("/system").text


def test_revisar_mostra_contagem_com_aria_label(web):
    client, app = web
    with app.state.sf() as s:
        b = make_search(s)
        for _ in range(2):
            _notif(s, b, make_listing(s, b))
        s.commit()
    nav = _nav(client.get("/searches").text)
    assert 'aria-label="Revisar, 2 alertas sem comentário"' in nav
    assert '<span class="conta">2</span>' in nav


def test_revisar_sem_pendencia_nao_mostra_numero(web):
    client, _app = web
    nav = _nav(client.get("/searches").text)
    assert 'class="conta"' not in nav and 'aria-label="Revisar' not in nav


def test_ponto_de_saude_tem_texto_para_leitor_de_tela(web):
    client, app = web
    app.state.worker = _Laco(utcnow() - timedelta(seconds=500))
    nav = _nav(client.get("/searches").text)
    assert 'class="ponto problema"' in nav
    assert "saúde: 1 aviso" in nav and "title=" in nav


# --------------------------------------------------------- resumo_do_menu


def test_sem_worker_e_sem_sinal_e_desconhecido(web):
    _client, app = web
    r = _resumo(app)
    assert r["nivel"] == "desconhecido" and r["problemas"] == []


def test_worker_saudavel_e_ok(web):
    _client, app = web
    app.state.worker = _Laco(utcnow())
    assert _resumo(app)["nivel"] == "ok"


def test_batida_velha_e_problema(web):
    _client, app = web
    app.state.worker = _Laco(utcnow() - timedelta(seconds=121))
    r = _resumo(app)
    assert r["nivel"] == "problema" and r["problemas"]


def test_laco_da_ia_parado_tambem_e_problema(web):
    _client, app = web
    app.state.worker = _Laco(utcnow())
    app.state.laco_ia = _Laco(utcnow() - timedelta(seconds=300))
    assert _resumo(app)["nivel"] == "problema"


def test_worker_morto_e_problema(web):
    _client, app = web
    app.state.worker = _Laco(utcnow(), vivo=False)
    assert _resumo(app)["nivel"] == "problema"


def test_freio_ativo_e_atencao_e_critico_e_problema(web):
    _client, app = web
    app.state.worker = _Laco(utcnow())
    with app.state.sf() as s:
        limites.registrar_bloqueio(s)
        s.commit()
        ativo = limites.estado_freio(s)
    assert ativo["ativo"]
    r = _resumo(app)
    expected = "problema" if ativo["critico"] else "atencao"
    assert r["nivel"] == expected
    with app.state.sf() as s:
        for _ in range(10):
            limites.registrar_bloqueio(s)
        s.commit()
        assert limites.estado_freio(s)["critico"]
    assert _resumo(app)["nivel"] == "problema"


def test_fila_de_ia_acima_de_50_e_atencao(web):
    _client, app = web
    app.state.worker = _Laco(utcnow())
    with app.state.sf() as s:
        b = make_search(s)
        for _ in range(51):
            li = make_listing(s, b)
            s.add(Analysis(listing_id=li.id, trigger="new", status="pending"))
        s.commit()
    r = _resumo(app)
    assert r["nivel"] == "atencao" and "IA" in r["problemas"][0]


def test_fila_do_telegram_acima_de_10_e_atencao(web):
    _client, app = web
    app.state.worker = _Laco(utcnow())
    with app.state.sf() as s:
        b = make_search(s)
        for _ in range(11):
            _notif(s, b, make_listing(s, b), status="pending")
        s.commit()
    r = _resumo(app)
    assert r["nivel"] == "atencao" and "Telegram" in r["problemas"][0]


def test_envio_incerto_e_atencao(web):
    _client, app = web
    app.state.worker = _Laco(utcnow())
    with app.state.sf() as s:
        b = make_search(s)
        _notif(s, b, make_listing(s, b), status="delivery_unknown")
        s.commit()
    r = _resumo(app)
    assert r["nivel"] == "atencao" and "incerta" in r["problemas"][0]


def test_busca_ativa_bloqueada_e_atencao_mas_pausada_nao(web):
    _client, app = web
    app.state.worker = _Laco(utcnow())
    with app.state.sf() as s:
        make_search(s, active=False, blocked_until=utcnow() + timedelta(hours=1))
        s.commit()
    assert _resumo(app)["nivel"] == "ok"
    with app.state.sf() as s:
        make_search(s, active=True, blocked_until=utcnow() + timedelta(hours=1))
        s.commit()
    r = _resumo(app)
    assert r["nivel"] == "atencao" and "bloqueada" in r["problemas"][0]


def test_nivel_e_o_pior_dos_sinais(web):
    _client, app = web
    app.state.worker = _Laco(utcnow() - timedelta(seconds=500))
    with app.state.sf() as s:
        b = make_search(s)
        _notif(s, b, make_listing(s, b), status="delivery_unknown")
        s.commit()
    r = _resumo(app)
    assert r["nivel"] == "problema" and len(r["problemas"]) == 2


def test_cache_de_15_segundos(web, _sem_cache):
    _client, app = web
    app.state.worker = _Laco(utcnow())
    app.state.menu_cache = None
    req = SimpleNamespace(app=app)
    primeiro = menu.resumo_do_menu(req)
    assert primeiro["sem_revisao"] == 0
    with app.state.sf() as s:
        b = make_search(s)
        _notif(s, b, make_listing(s, b))
        s.commit()
    _sem_cache["agora"] += 14.9
    assert menu.resumo_do_menu(req)["sem_revisao"] == 0
    _sem_cache["agora"] += 0.2
    assert menu.resumo_do_menu(req)["sem_revisao"] == 1


def test_erro_de_banco_vira_desconhecido_sem_500(web):
    _client, app = web

    def quebrado():
        raise RuntimeError("banco fora")

    app.state.sf = quebrado
    app.state.menu_cache = None
    res = menu.resumo_do_menu(SimpleNamespace(app=app))
    assert res == {"nivel": "desconhecido", "problemas": [], "sem_revisao": 0, "detalhes": []}


def test_pagina_abre_mesmo_com_menu_quebrado(web, monkeypatch):
    client, app = web

    def quebrado(_request):
        raise RuntimeError("x")

    monkeypatch.setattr(menu, "_calcular", quebrado)
    app.state.menu_cache = None
    r = client.get("/searches")
    assert r.status_code == 200
    assert 'class="ponto desconhecido"' in r.text


# ------------------------------------------------------------ sem_revisao


def test_sem_revisao_conta_so_enviados_sem_comentario_dos_ultimos_7_dias(web):
    _client, app = web
    with app.state.sf() as s:
        b = make_search(s)
        _notif(s, b, make_listing(s, b), dias=0)  # counts
        _notif(s, b, make_listing(s, b), dias=6)  # counts
        _notif(s, b, make_listing(s, b), dias=8)  # old
        _notif(s, b, make_listing(s, b), comentario="ok")  # commented
        _notif(s, b, make_listing(s, b), status="pending")  # not sent
        _notif(s, b, make_listing(s, b), status="failed")  # failed
        s.commit()
        assert menu._sem_revisao(s, utcnow()) == 2
    assert _resumo(app)["sem_revisao"] == 2


def test_detalhes_dizem_a_secao_do_sistema_de_cada_problema(web):
    _client, app = web
    app.state.worker = _Laco(utcnow() - timedelta(seconds=500))
    with app.state.sf() as s:
        b = make_search(s)
        _notif(s, b, make_listing(s, b), status="delivery_unknown")
        s.commit()
    r = _resumo(app)
    assert [d["secao"] for d in r["detalhes"]] == ["filas-ia", "envios-incertos"]
    assert [d["frase"] for d in r["detalhes"]] == r["problemas"]


def test_saude_agora_ignora_o_cache_do_menu(web):
    _client, app = web
    app.state.worker = _Laco(utcnow())
    req = SimpleNamespace(app=app)
    assert menu.resumo_do_menu(req)["nivel"] == "ok"
    with app.state.sf() as s:
        b = make_search(s)
        _notif(s, b, make_listing(s, b), status="delivery_unknown")
        s.commit()
    assert menu.resumo_do_menu(req)["nivel"] == "ok"  # still cached
    assert menu.saude_agora(req)["nivel"] == "atencao"


def test_favicon_responde_svg_sem_exigir_sessao(web):
    client, _app = web
    resp = client.get("/favicon.ico")
    assert resp.status_code == 200
    assert "image/svg+xml" in resp.headers["content-type"]
    assert "<svg" in resp.text


def test_configuracao_incompleta_e_atencao_com_link_para_a_secao(web, monkeypatch):
    monkeypatch.setattr(
        menu.assistente, "faltando", lambda _s, _cfg: [("ia", "IA"), ("telegram", "Telegram")]
    )
    _client, app = web
    app.state.worker = _Laco(utcnow())
    r = _resumo(app)
    assert r["nivel"] == "atencao"
    assert any(d["secao"] == "configuracao" and "IA" in d["frase"] for d in r["detalhes"])
