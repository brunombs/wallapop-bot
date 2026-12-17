"""System page with the former Status inside: aggregates existing sources
(worker, searches, brake, database, countable silence) and adds no new one.

Current health sits at the top; heavy sections (Profiles, Countable silence,
Database) load on demand from `/system/secao/<nome>`."""

import json
import re
from datetime import timedelta

import pytest

from app.api import menu
from app.db import utcnow
from app.models import Analysis, Notification
from tests.factories import make_listing, make_search

SECOES = (
    "envios-incertos",
    "filas-ia",
    "buscas",
    "perfis",
    "silencio",
    "autofreio",
    "banco",
    "avisos",
    "configuracao",
)


class _Laco:
    def __init__(self, batida, vivo=True):
        self.last_loop_at = batida
        self.last_beat_at = batida
        self._vivo = vivo

    def is_alive(self):
        return self._vivo


@pytest.fixture(autouse=True)
def _configuracao_completa(monkeypatch):
    """Health tests start from a complete setup."""
    monkeypatch.setattr(menu.assistente, "faltando", lambda _s, _cfg: [])


def _incerto(s, search):
    li = make_listing(s, search)
    s.add(
        Notification(
            listing_id=li.id,
            search_id=search.id,
            chat_id="1",
            reason="new",
            text="x",
            status="delivery_unknown",
            price_at=1.0,
            score=80,
        )
    )


def _secao(html, id_):
    """A section's `<details>` element, from open to close tag."""
    return re.search(rf'<details class="secao" id="{id_}".*?</details>', html, re.S)


# ------------------------------------------------------------- redirect


def test_status_redireciona_para_o_sistema(web):
    client, _app = web
    resp = client.get("/status", follow_redirects=False)
    assert resp.status_code == 303
    assert resp.headers["location"] == "/system"
    # an old bookmark ends up on the System page
    assert client.get("/status").url.path == "/system"


def test_health_continua_no_ar(web):
    client, _app = web
    assert client.get("/health").status_code == 200


# --------------------------------------------------------- health on top


def test_sem_worker_diz_sem_dado(web):
    client, _app = web
    page = client.get("/system").text
    assert "sem dado: o worker não está rodando neste processo" in page
    assert "verificado agora" in page


def test_tudo_funcionando_sem_problema(web):
    client, app = web
    app.state.worker = _Laco(utcnow())
    page = client.get("/system").text
    assert "tudo funcionando" in page
    assert 'class="saude-lista"' not in page


def test_problemas_viram_lista_com_ancora_para_a_secao(web):
    client, app = web
    app.state.worker = _Laco(utcnow() - timedelta(seconds=500))
    with app.state.sf() as s:
        _incerto(s, make_search(s))
        s.commit()
    page = client.get("/system").text
    assert "2 problemas" in page
    topo = page.split('class="saude-lista"')[1].split("</ul>")[0]
    assert 'href="#filas-ia"' in topo and 'href="#envios-incertos"' in topo
    assert "entrega incerta" in topo
    # every anchor points to a section that exists on the page
    for alvo in re.findall(r'href="#([a-z-]+)"', topo):
        assert f'id="{alvo}"' in page


def test_um_problema_so_diz_problema_no_singular(web):
    client, app = web
    app.state.worker = _Laco(utcnow())
    with app.state.sf() as s:
        _incerto(s, make_search(s))
        s.commit()
    assert "1 aviso<" in client.get("/system").text


def test_a_saude_da_pagina_nao_usa_o_cache_do_menu(web):
    """The menu caches for 15 s; the System page shows the current state."""
    client, app = web
    app.state.worker = _Laco(utcnow())
    assert "tudo funcionando" in client.get("/system").text
    with app.state.sf() as s:
        _incerto(s, make_search(s))
        s.commit()
    page = client.get("/system").text
    assert "1 aviso<" in page and "entrega incerta" in page


def test_worker_ausente_com_outro_sinal_avisa_que_nao_ha_dado_dele(web):
    client, app = web
    with app.state.sf() as s:
        _incerto(s, make_search(s))
        s.commit()
    page = client.get("/system").text
    assert "Sem dado do worker" in page and "1 aviso<" in page


def test_secao_com_problema_ganha_o_quadradinho(web):
    client, app = web
    app.state.worker = _Laco(utcnow())
    with app.state.sf() as s:
        _incerto(s, make_search(s))
        s.commit()
    page = client.get("/system").text
    assert "tem aviso" in _secao(page, "envios-incertos").group(0)
    assert "tem aviso" not in _secao(page, "autofreio").group(0)


# --------------------------------------------------------------- sections


def test_todas_as_secoes_existem_na_ordem_pedida(web):
    client, _app = web
    page = client.get("/system").text
    posicoes = [page.index(f'<details class="secao" id="{id_}"') for id_ in SECOES]
    assert posicoes == sorted(posicoes)


def test_envios_incertos_abre_sozinha_so_com_n_maior_que_zero(web):
    client, app = web
    zerada = _secao(client.get("/system").text, "envios-incertos").group(0)
    assert " open" not in zerada.split(">")[0]
    assert "Envios incertos (0)" in zerada
    with app.state.sf() as s:
        _incerto(s, make_search(s))
        s.commit()
    aberta = _secao(client.get("/system").text, "envios-incertos").group(0)
    assert " open" in aberta.split(">")[0]
    assert "Envios incertos (1)" in aberta


def test_so_envios_incertos_abre_sozinha_e_as_outras_ficam_recolhidas(web):
    client, app = web
    with app.state.sf() as s:
        _incerto(s, make_search(s))
        s.commit()
    page = client.get("/system").text
    for id_ in SECOES[1:]:
        assert " open" not in _secao(page, id_).group(0).split(">")[0]


def test_secoes_pesadas_nao_sao_montadas_na_pagina(web):
    """Profiles, Silence and Database arrive only when opened: the page has the
    placeholder and the "ver" link, not the expensive queries."""
    client, _app = web
    page = client.get("/system").text
    for nome in ("perfis", "silencio", "banco"):
        corpo = _secao(page, nome).group(0)
        assert f'data-fragmento="/system/secao/{nome}?fragmento=1"' in corpo
        assert f'href="/system/secao/{nome}"' in corpo
        assert "<table" not in corpo


def test_fragmentos_renderizam_o_corpo_sem_a_pagina(web):
    client, _app = web
    for nome, marca in (
        ("perfis", "Buscas ativas"),
        ("silencio", "Recusas por motivo"),
        ("banco", "Fazer backup agora"),
    ):
        resp = client.get(f"/system/secao/{nome}?fragmento=1")
        assert resp.status_code == 200
        assert marca in resp.text
        assert "<html" not in resp.text and "<nav" not in resp.text


def test_fragmento_sem_js_abre_numa_pagina_propria(web):
    client, _app = web
    resp = client.get("/system/secao/perfis")
    assert resp.status_code == 200
    assert "<html" in resp.text and "Buscas ativas" in resp.text
    assert 'href="/system"' in resp.text


def test_fragmento_desconhecido_e_404(web):
    client, _app = web
    assert client.get("/system/secao/nada").status_code == 404
    # cheap sections have no fragment: everything comes with the page
    assert client.get("/system/secao/buscas").status_code == 404


def test_configuracao_mantem_os_formularios_e_o_aviso_de_secao_nao_salva(web):
    client, _app = web
    corpo = _secao(client.get("/system").text, "configuracao").group(0)
    for secao in (
        "Gemini",
        "Centro regional",
        "Telegram: bot e grupo principal",
        "Telegram: chat de ops",
    ):
        assert f'data-secao="{secao}"' in corpo
    assert 'name="gemini_api_key"' in corpo
    assert "/system/telegram/topico" in corpo and "/system/telegram/test" in corpo


def test_filas_e_ia_tem_faixa_cotas_e_teste_de_ia(web):
    client, _app = web
    corpo = _secao(client.get("/system").text, "filas-ia").group(0)
    for rotulo in (
        "Fila de IA",
        "Falhas definitivas",
        "Fila do Telegram",
        "Pendente mais antigo",
        "Aguardando vendedor",
        "Cota de vendedores hoje",
        "Reserva para alertas",
    ):
        assert rotulo in corpo
    assert 'action="/system/ia/test"' in corpo and "<table" in corpo


# ------------------------------------------- what the former Status showed


def test_pagina_renderiza_com_banco_vazio(web):
    """With no search, analysis or notification the route must not crash, and
    every counter shows zero."""
    client, _app = web
    page = client.get("/system")
    assert page.status_code == 200
    assert "Sistema" in page.text
    for nome in ("perfis", "silencio", "banco"):
        assert client.get(f"/system/secao/{nome}?fragmento=1").status_code == 200


def test_total_remoto_ausente_mostra_interrogacao_nunca_zero(web):
    """`Search.total_remoto` None means "unknown"; "0" would falsely claim
    Wallapop reported zero results."""
    client, app = web
    with app.state.sf() as s:
        make_search(s, name="busca sem varredura completa ainda")
        s.commit()
    page = client.get("/system")
    assert page.status_code == 200
    assert "?" in page.text
    assert "busca sem varredura completa ainda" in page.text


def test_total_remoto_presente_aparece_como_numero(web):
    client, app = web
    with app.state.sf() as s:
        search = make_search(s, name="busca com total")
        search.total_remoto = 6512
        s.commit()
    page = client.get("/system")
    assert "6512" in page.text


def test_recusa_semeada_aparece_por_motivo_e_no_total(web):
    """An Analysis with is_product=False and refused_reason in the extracted
    payload counts in `recusas` (top by reason + total)."""
    client, app = web
    with app.state.sf() as s:
        search = make_search(s)
        listing = make_listing(s, search, id="recusado-1", title="algo qualquer")
        s.add(
            Analysis(
                listing_id=listing.id,
                trigger="new",
                status="skipped",
                is_product=False,
                extracted=json.dumps(
                    {"refused_reason": "nao e o produto do perfil"}, ensure_ascii=False
                ),
            )
        )
        s.commit()
    page = client.get("/system/secao/silencio?fragmento=1")
    assert page.status_code == 200
    assert "nao e o produto do perfil" in page.text


def test_busca_bloqueada_mostra_nivel_e_cooldown(web):
    """A search with blocked_until/block_level shows up in the per-search table
    with its block level."""
    client, app = web
    with app.state.sf() as s:
        search = make_search(s, name="busca bloqueada agora")
        search.blocked_until = utcnow() + timedelta(minutes=10)
        search.block_level = 2
        s.commit()
    page = client.get("/system")
    assert page.status_code == 200
    assert "busca bloqueada agora" in page.text
    assert "bloqueada, nível 2" in page.text


def test_fora_do_catalogo_mostra_geracao_nao_declarada(web):
    """`unknown` in the effective payload and a listing with no key count
    together: this is where Ray-Ban's "geracao nao declarada" shows up."""
    client, app = web
    with app.state.sf() as s:
        search = make_search(s)
        listing = make_listing(s, search, id="rayban-1", title="Ray-Ban Meta")
        s.add(
            Analysis(
                listing_id=listing.id,
                trigger="new",
                status="done",
                is_product=True,
                profile_key="rayban",
                variant_key=None,
                fallback_key=None,
                extracted=json.dumps({"unknown": "geracao nao declarada"}, ensure_ascii=False),
            )
        )
        s.commit()
    page = client.get("/system/secao/silencio?fragmento=1")
    assert page.status_code == 200
    assert "geracao nao declarada" in page.text
    assert "rayban" in page.text.lower()
