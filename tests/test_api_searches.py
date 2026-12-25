"""Searches in the panel: creating, validating and editing."""

import re
from urllib.parse import unquote_plus

import pytest

from app.api.glossario import DICAS
from app.models import Search
from tests.factories import make_search
from tests.fakes import FakeWallapopClient, item

URL = "https://es.wallapop.com/search?keywords=iphone+13+pro&min_sale_price=150"


def _create(client, app, url=URL, name="iphone 13 pro", **extra):
    app.state.client_factory = lambda: FakeWallapopClient(
        pages=[[item("x1"), item("x2"), item("x3")]]
    )
    dados = {
        "name": name,
        "url": url,
        "chat_id": "-100555",
        "min_score": "70",
        "interval_minutes": "5",
        "price_drop_pct": "10",
        "profile_key": "iphone",
    }
    dados.update(extra)
    # None in `extra` means "field missing from the POST"
    dados = {k: v for k, v in dados.items() if v is not None}
    return client.post("/searches", data=dados, follow_redirects=False)


def test_criar_busca_valida_na_hora(web):
    client, app = web
    resp = _create(client, app)
    assert resp.status_code == 303
    assert "3%20anuncios" in resp.headers["location"] or "3+anuncios" in resp.headers[
        "location"
    ].replace("%20", "+")
    with app.state.sf() as s:
        search = s.query(Search).one()
        assert search.name == "iphone 13 pro"
        assert search.chat_id == "-100555"
        assert '"keywords"' in search.api_params
        assert search.baseline_done is False
    page = client.get("/searches")
    assert "iphone 13 pro" in page.text


def test_busca_nova_nasce_sem_teto_e_sem_lista_de_variantes(sf):
    """The default of the three columns is the previous behaviour."""
    with sf() as s:
        busca = make_search(s)
        s.commit()
        assert busca.teto_eur is None
        assert busca.margem_pct == 25
        assert busca.variantes_permitidas == ""


def test_criar_busca_grava_teto_margem_e_variantes(web):
    client, app = web
    _create(
        client,
        app,
        teto_eur="120",
        margem_pct="25",
        variantes_permitidas="iphone_12_pro*, iphone_12_pro_max*",
    )
    with app.state.sf() as s:
        busca = s.query(Search).one()
        assert busca.teto_eur == 120
        assert busca.margem_pct == 25
        assert busca.variantes_permitidas == "iphone_12_pro*, iphone_12_pro_max*"


def test_teto_vazio_vira_null_e_nao_zero(web):
    """Empty means "no ceiling: the score alone decides". Zero would mean
    "nothing passes on price", which is not what a blank field means."""
    client, app = web
    _create(client, app, teto_eur="")
    with app.state.sf() as s:
        assert s.query(Search).one().teto_eur is None


def test_teto_zero_e_gravado_como_zero(web):
    client, app = web
    _create(client, app, teto_eur="0")
    with app.state.sf() as s:
        assert s.query(Search).one().teto_eur == 0


def test_margem_fora_de_0_100_e_recusada(web):
    client, app = web
    resp = _create(client, app, margem_pct="500")
    assert resp.status_code == 303
    assert "argem" in resp.headers["location"]
    with app.state.sf() as s:
        assert s.query(Search).count() == 0


def test_teto_ilegivel_recusa_a_busca_em_vez_de_ignorar_o_campo(web):
    """A ceiling the owner typed and the bot ignored would make the search alert
    on score alone without anyone knowing."""
    client, app = web
    resp = _create(client, app, teto_eur="cento e vinte")
    assert resp.status_code == 303
    with app.state.sf() as s:
        assert s.query(Search).count() == 0


def test_criar_busca_com_url_invalida_nao_cria(web):
    client, app = web
    resp = _create(client, app, url="https://google.com/search?q=x")
    assert resp.status_code == 303
    with app.state.sf() as s:
        assert s.query(Search).count() == 0


def test_criar_busca_trava_intervalo_fora_da_faixa_segura(web):
    client, app = web
    app.state.client_factory = lambda: FakeWallapopClient(pages=[[item("x1")]])

    client.post(
        "/searches",
        data={
            "name": "intervalo ruim",
            "url": URL,
            "chat_id": "",
            "min_score": "70",
            "interval_minutes": "0",
            "price_drop_pct": "10",
            "profile_key": "iphone",
        },
    )

    with app.state.sf() as s:
        assert s.query(Search).one().interval_minutes == 1


def test_criar_busca_trava_score_na_escala_de_zero_a_cem(web):
    client, app = web
    app.state.client_factory = lambda: FakeWallapopClient(pages=[[item("x1")]])

    client.post(
        "/searches",
        data={
            "name": "score ruim",
            "url": URL,
            "chat_id": "",
            "min_score": "-1",
            "interval_minutes": "5",
            "price_drop_pct": "10",
            "profile_key": "iphone",
        },
    )

    with app.state.sf() as s:
        assert s.query(Search).one().min_score == 0


def test_acoes_toggle_rebaseline_archive_update(web):
    client, app = web
    _create(client, app)
    with app.state.sf() as s:
        search = s.query(Search).one()
        search.baseline_done = True
        s.commit()
        sid = search.id

    client.post(f"/searches/{sid}/toggle")
    with app.state.sf() as s:
        assert s.get(Search, sid).active is False

    client.post(
        f"/searches/{sid}/update",
        data={
            "name": "iphone 13 pro ES",
            "chat_id": "-100777",
            "min_score": "80",
            "interval_minutes": "10",
            "price_drop_pct": "15",
        },
    )
    with app.state.sf() as s:
        search = s.get(Search, sid)
        assert (
            search.min_score,
            search.interval_minutes,
            search.price_drop_pct,
            search.chat_id,
        ) == (80, 10, 15, "-100777")

    client.post(f"/searches/{sid}/rebaseline")
    with app.state.sf() as s:
        assert s.get(Search, sid).baseline_done is False

    client.post(f"/searches/{sid}/archive")
    with app.state.sf() as s:
        search = s.get(Search, sid)
        assert search.archived is True and search.active is False


def test_update_sem_os_campos_de_alvo_nao_apaga_o_alvo(web):
    """A POST to /update without the target fields must not erase them.

    Losing `variantes_permitidas` makes the search alert on any variant; losing
    the ceiling silences the new target. Both fail silently.
    """
    client, app = web
    _create(client, app, teto_eur="120", margem_pct="30", variantes_permitidas="iphone_12_pro*")
    with app.state.sf() as s:
        sid = s.query(Search).one().id

    client.post(
        f"/searches/{sid}/update",
        data={
            "name": "so o nome mudou",
            "chat_id": "-100555",
            "min_score": "70",
            "interval_minutes": "5",
            "price_drop_pct": "10",
        },
    )

    with app.state.sf() as s:
        busca = s.get(Search, sid)
        assert busca.name == "so o nome mudou"
        assert busca.teto_eur == 120
        assert busca.margem_pct == 30
        assert busca.variantes_permitidas == "iphone_12_pro*"


def test_update_com_teto_vazio_limpa_o_teto(web):
    """A present but empty field means "no ceiling", on purpose."""
    client, app = web
    _create(client, app, teto_eur="120")
    with app.state.sf() as s:
        sid = s.query(Search).one().id

    client.post(
        f"/searches/{sid}/update",
        data={
            "name": "n",
            "chat_id": "-100555",
            "min_score": "70",
            "interval_minutes": "5",
            "price_drop_pct": "10",
            "teto_eur": "",
            "margem_pct": "25",
            "variantes_permitidas": "",
        },
    )

    with app.state.sf() as s:
        assert s.get(Search, sid).teto_eur is None


def test_editar_busca_trava_intervalo_que_estouraria_o_agendador(web):
    client, app = web
    _create(client, app)
    with app.state.sf() as s:
        sid = s.query(Search).one().id

    client.post(
        f"/searches/{sid}/update",
        data={
            "name": "intervalo enorme",
            "chat_id": "",
            "min_score": "70",
            "interval_minutes": str(2**63 - 1),
            "price_drop_pct": "10",
        },
    )

    with app.state.sf() as s:
        assert s.get(Search, sid).interval_minutes == 525_600


def test_editar_busca_trava_score_na_escala_de_zero_a_cem(web):
    client, app = web
    _create(client, app)
    with app.state.sf() as s:
        sid = s.query(Search).one().id

    client.post(
        f"/searches/{sid}/update",
        data={
            "name": "score enorme",
            "chat_id": "",
            "min_score": "101",
            "interval_minutes": "5",
            "price_drop_pct": "10",
        },
    )

    with app.state.sf() as s:
        assert s.get(Search, sid).min_score == 100


def test_acao_em_busca_inexistente_redireciona(web):
    client, _app = web
    resp = client.post("/searches/9999/toggle", follow_redirects=False)
    assert resp.status_code == 303


# --------------------------------------------- profile selector ---


def test_pagina_de_buscas_mostra_o_seletor_de_perfil(web):
    client, _app = web
    page = client.get("/searches")
    assert 'name="profile_key"' in page.text
    assert 'value="iphone"' in page.text
    assert 'value="macbook"' in page.text


def test_pagina_de_buscas_explica_o_que_notificar_acervo_faz(web):
    client, app = web
    _create(client, app)  # the edit form also has the select box
    page = client.get("/searches").text
    assert "sem efeito ate o fluxo de acervo existir" not in page
    assert "refazer a primeira leitura" in DICAS["acervo"]
    assert "Ainda sem efeito" not in DICAS["acervo"]


def test_formulario_novo_nao_pre_seleciona_o_tipo_de_produto(web):
    client, _app = web
    page = client.get("/searches").text
    seletor = re.search(r'<select id="nb-perfil".*?</select>', page, re.S).group(0)
    assert "required" in seletor
    assert '<option value="">escolha…</option>' in seletor
    assert "selected" not in seletor


@pytest.mark.parametrize("extra", [{"profile_key": ""}, {"profile_key": None}])
def test_criar_busca_sem_tipo_de_produto_recusa_com_erro_claro(web, extra):
    """Without a profile choice nothing is saved: defaulting to "generico" would
    alert the wrong models."""
    client, app = web
    resp = _create(client, app, url="https://es.wallapop.com/search?keywords=bicicleta", **extra)
    assert resp.status_code == 303
    assert "Escolha o tipo de produto" in unquote_plus(resp.headers["location"])
    with app.state.sf() as s:
        assert s.query(Search).count() == 0


def test_tipo_de_produto_em_branco_e_detectado_pelas_palavras(web):
    client, app = web
    _create(client, app, profile_key="")
    with app.state.sf() as s:
        assert s.query(Search).one().profile_key == "iphone"


def test_formulario_novo_tem_um_campo_so_e_o_resto_preenchido_por_ele(web):
    client, _app = web
    page = client.get("/searches").text
    assert "O que você procura?" in page
    assert 'id="nb-sugestao"' in page
    assert 'id="nb-aviso-modelos"' in page
    assert "Quanto você pagaria no máximo?" in page
    form = page.split('<section class="nova"')[1].split("</section>")[0]
    # nothing of the old advanced block or filters is left in the creation form
    for nome in (
        "min_score",
        "margem_pct",
        "interval_minutes",
        "price_drop_pct",
        "cidade",
        "chat_id",
        "regras",
        "sensor",
        "notify_backlog",
        "bloquear_vendedor_suspeito",
        "filtros_enviados",
    ):
        assert f'name="{nome}"' not in form, nome


def test_criar_busca_com_perfil_grava_profile_key(web):
    client, app = web
    app.state.client_factory = lambda: FakeWallapopClient(pages=[[item("y1")]])
    resp = client.post(
        "/searches",
        data={
            "name": "macbooks",
            "url": URL,
            "chat_id": "-100555",
            "min_score": "70",
            "interval_minutes": "5",
            "price_drop_pct": "10",
            "profile_key": "macbook",
        },
        follow_redirects=False,
    )
    assert resp.status_code == 303
    with app.state.sf() as s:
        search = s.query(Search).one()
        assert search.profile_key == "macbook"


def test_criar_busca_com_perfil_desconhecido_nao_cria(web):
    client, app = web
    app.state.client_factory = lambda: FakeWallapopClient(pages=[[item("y1")]])
    resp = client.post(
        "/searches",
        data={
            "name": "x",
            "url": URL,
            "chat_id": "-100555",
            "min_score": "70",
            "interval_minutes": "5",
            "price_drop_pct": "10",
            "profile_key": "nao_existe",
        },
        follow_redirects=False,
    )
    assert resp.status_code == 303
    with app.state.sf() as s:
        assert s.query(Search).count() == 0


def test_editar_busca_troca_o_perfil(web):
    client, app = web
    _create(client, app)
    with app.state.sf() as s:
        search = s.query(Search).one()
        search.baseline_done = True
        s.commit()
        sid = search.id

    client.post(
        f"/searches/{sid}/update",
        data={
            "name": "iphone 13 pro ES",
            "chat_id": "-100777",
            "min_score": "80",
            "interval_minutes": "10",
            "price_drop_pct": "15",
            "profile_key": "iphone",
        },
    )
    with app.state.sf() as s:
        assert s.get(Search, sid).profile_key == "iphone"


def test_previa_do_cadastro_passa_pela_fila_unica(web):
    """The preview goes through the same gate as the worker."""
    from app.api.rotas_local import _client
    from app.limites import RequestGate

    client, app = web
    assert isinstance(app.state.gate, RequestGate)
    app.state.client_factory = None

    class _Requisicao:
        pass

    req = _Requisicao()
    req.app = app
    assert _client(req)._gate is app.state.gate


# ======================================================= autosave
#
# Searches save automatically: update/toggle answer JSON to requests with
# `Accept: application/json`; without the header they still redirect.


def _busca(app, **kw):
    kw.setdefault("chat_id", "")
    with app.state.sf() as s:
        busca = make_search(s, **kw)
        s.commit()
        return busca.id


def _editar(client, sid, **extra):
    dados = {
        "name": "busca",
        "chat_id": "",
        "min_score": "70",
        "interval_minutes": "5",
        "price_drop_pct": "10",
        "profile_key": "generico",
        **extra,
    }
    return client.post(
        f"/searches/{sid}/update", data={k: v for k, v in dados.items() if v is not None}
    )


def test_editar_com_campo_em_branco_apaga_o_valor(web):
    client, app = web
    sid = _busca(
        app,
        chat_id="-100111",
        teto_eur=350,
        regras="carro",
        variantes_permitidas="128GB",
        centro_nome="Sevilla",
        centro_lat=37.38,
        centro_lon=-5.97,
    )
    em_branco = {"teto_eur": "", "regras": "", "variantes_permitidas": "", "cidade": ""}
    assert _editar(client, sid, **em_branco).status_code == 200
    with app.state.sf() as s:
        b = s.get(Search, sid)
        assert (b.chat_id, b.teto_eur, b.regras, b.variantes_permitidas) == ("", None, "", "")
        assert (b.centro_nome, b.centro_lat, b.centro_lon) == ("", None, None)


def test_editar_sem_o_campo_mantem_o_valor(web):
    client, app = web
    guardado = {"teto_eur": 350, "regras": "carro", "variantes_permitidas": "128GB"}
    sid = _busca(app, centro_nome="Sevilla", centro_lat=37.38, centro_lon=-5.97, **guardado)
    assert _editar(client, sid).status_code == 200
    with app.state.sf() as s:
        b = s.get(Search, sid)
        assert {campo: getattr(b, campo) for campo in guardado} == guardado
        assert b.centro_nome == "Sevilla"


@pytest.mark.parametrize("campo", ["name", "chat_id"])
def test_editar_sem_campo_obrigatorio_e_recusado(web, campo):
    client, app = web
    sid = _busca(app, name="iphone", chat_id="-100111")
    assert _editar(client, sid, **{campo: None}).status_code == 422
    with app.state.sf() as s:
        b = s.get(Search, sid)
        assert (b.name, b.chat_id) == ("iphone", "-100111")


def test_editar_com_margem_ou_raio_em_branco_nao_salva(web):
    client, app = web
    sid = _busca(app, name="iphone", margem_pct=30)
    _editar(client, sid, name="outro", margem_pct="")
    _editar(client, sid, name="outro", raio_km="")
    with app.state.sf() as s:
        b = s.get(Search, sid)
        assert (b.name, b.margem_pct) == ("iphone", 30)
