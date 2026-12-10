import re
from datetime import timedelta
from urllib.parse import unquote_plus

import pytest
from markupsafe import escape

from app.api.glossario import DICAS
from app.api.routes import alertas_7_dias
from app.db import utcnow
from app.models import Notification, Search
from app.settings_store import set_setting
from app.telegram_topicos import FALHOU, INEXISTENTE, REABERTO
from app.wallapop.client import WallapopError
from tests.factories import make_listing, make_search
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
    # None em `extra` quer dizer "campo ausente do POST"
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
    """O padrão das três colunas É o comportamento de antes da spec."""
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
    """Vazio é "sem teto: só o score decide". Zero seria "nada passa pelo
    preço" — dito de propósito, e não é o que um campo em branco quer dizer."""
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
    """Teto que o dono digitou e o bot ignorou seria o pior desfecho deste
    campo: a busca nasceria alertando por score puro, sem ninguém saber."""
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
    """Um POST em /update que nao mande os campos de alvo nao pode apaga-los.

    Perder `variantes_permitidas` faz a busca voltar a alertar qualquer
    variante; perder o teto deixa o alvo novo mudo. Nos dois casos em
    silencio, que e o pior jeito de errar aqui.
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
    """Campo presente e vazio e "sem teto", dito de proposito pelo dono."""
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


# --------------------------------------------- seletor de perfil (T1.21) ---
#
# Ate aqui o formulario de busca nao tinha campo nenhum de tipo de produto:
# toda busca nascia "generico" e os outros cinco perfis de codigo ficavam
# inalcancaveis em producao (ver preocupacao #1 do relatorio da T1.12, e o
# item designado a esta tarefa no ledger).


def test_pagina_de_buscas_mostra_o_seletor_de_perfil(web):
    client, _app = web
    page = client.get("/searches")
    assert 'name="profile_key"' in page.text
    assert 'value="iphone"' in page.text
    assert 'value="macbook"' in page.text


def test_pagina_de_buscas_explica_o_que_notificar_acervo_faz(web):
    client, app = web
    _create(client, app)  # o formulario de edicao tambem tem a caixa
    page = client.get("/searches").text
    assert "sem efeito ate o fluxo de acervo existir" not in page
    assert page.count("alerta também o que já está à venda") == 2
    assert "refazer baseline" in DICAS["acervo"]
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
    """26/11: duas buscas de iPhone nasceram "genericas" por causa do padrao e
    alertaram modelos errados. Sem escolha, nada e gravado."""
    client, app = web
    resp = _create(client, app, **extra)
    assert resp.status_code == 303
    assert "Escolha o tipo de produto" in unquote_plus(resp.headers["location"])
    with app.state.sf() as s:
        assert s.query(Search).count() == 0


def test_formulario_avisa_sobre_teto_sem_variantes(web):
    client, _app = web
    page = client.get("/searches").text
    assert 'id="nb-aviso-teto"' in page
    assert "qualquer modelo abaixo do teto alerta" in page


def test_formulario_tem_lugar_para_sugerir_o_tipo_pela_url(web):
    client, _app = web
    page = client.get("/searches").text
    assert 'id="nb-sugestao"' in page
    assert re.search(r'<option value="iphone" data-sugere="[^"]*iphone', page)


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
    """A prévia furava o espacamento: agora ela entra na mesma fila do worker."""
    from app.api.routes import _client
    from app.limites import RequestGate

    client, app = web
    assert isinstance(app.state.gate, RequestGate)
    app.state.client_factory = None

    class _Requisicao:
        pass

    req = _Requisicao()
    req.app = app
    assert _client(req)._gate is app.state.gate


JSON = {"Accept": "application/json"}


# ======================================================= onda 2 (frontend novo)
#
# Buscas com salvamento automatico: update/toggle respondem JSON a quem pede
# `Accept: application/json`, e o caminho sem o cabecalho continua o redirect.


def _busca(app, **kw):
    kw.setdefault("chat_id", "")
    with app.state.sf() as s:
        busca = make_search(s, **kw)
        s.commit()
        return busca.id


def _form(**extra):
    dados = {
        "name": "iphone",
        "chat_id": "",
        "min_score": "70",
        "interval_minutes": "5",
        "price_drop_pct": "10",
        "profile_key": "iphone",
        "teto_eur": "350",
        "margem_pct": "25",
    }
    dados.update(extra)
    return {k: v for k, v in dados.items() if v is not None}


def test_update_em_json_devolve_o_resumo_da_linha(web):
    client, app = web
    sid = _busca(app, name="iphone")
    resp = client.post(f"/searches/{sid}/update", data=_form(teto_eur="300"), headers=JSON)
    assert resp.status_code == 200
    corpo = resp.json()
    assert corpo["ok"] is True and corpo["msg"] == "Busca atualizada."
    assert corpo["busca"]["id"] == sid
    assert corpo["busca"]["resumo"] == "até 300 €"
    assert corpo["busca"]["estado"] == "ativa"
    assert corpo["busca"]["alertas_texto"] == "0 alertas · 7 dias"
    with app.state.sf() as s:
        assert s.get(Search, sid).teto_eur == 300


def test_update_em_json_sem_teto_resume_pela_nota(web):
    client, app = web
    sid = _busca(app)
    corpo = client.post(
        f"/searches/{sid}/update", data=_form(teto_eur="", min_score="80"), headers=JSON
    ).json()
    assert corpo["busca"]["resumo"] == "nota ≥ 80"


@pytest.mark.parametrize(
    "extra, trecho",
    [
        ({"teto_eur": "-5"}, "teto"),
        ({"min_score": "101"}, "nota"),
        ({"min_score": "-1"}, "nota"),
        ({"margem_pct": "150"}, "margem"),
        ({"interval_minutes": "0"}, "intervalo"),
        ({"price_drop_pct": "0"}, "queda"),
        ({"name": "   "}, "nome"),
    ],
)
def test_update_em_json_recusa_valor_fora_da_faixa_sem_gravar(web, extra, trecho):
    """Sem JSON o servidor arredonda em silencio (testes acima); com JSON a
    tela mostra o que o dono digitou, entao recusar e o unico jeito honesto."""
    client, app = web
    sid = _busca(app, teto_eur=200, min_score=70, name="original")
    resp = client.post(
        f"/searches/{sid}/update",
        data=_form(**{"name": "original", "teto_eur": "200", **extra}),
        headers=JSON,
    )
    assert resp.status_code == 400
    corpo = resp.json()
    assert corpo["ok"] is False and trecho in corpo["msg"]
    assert corpo["busca"] is None
    with app.state.sf() as s:
        busca = s.get(Search, sid)
        assert (busca.teto_eur, busca.min_score, busca.name) == (200, 70, "original")


def test_update_em_json_de_busca_inexistente_e_404(web):
    client, _app = web
    resp = client.post("/searches/9999/update", data=_form(), headers=JSON)
    assert resp.status_code == 404
    assert resp.json()["ok"] is False


def test_update_sem_json_segue_arredondando_e_redirecionando(web):
    """O caminho sem o cabecalho nao mudou: redirect 303 e valor travado."""
    client, app = web
    sid = _busca(app)
    resp = client.post(
        f"/searches/{sid}/update",
        data=_form(min_score="101", teto_eur="-5"),
        follow_redirects=False,
    )
    assert resp.status_code == 303
    assert "msg=" in resp.headers["location"]
    with app.state.sf() as s:
        busca = s.get(Search, sid)
        assert (busca.min_score, busca.teto_eur) == (100, 0)


def test_update_em_json_com_erro_de_perfil_tambem_e_400(web):
    client, app = web
    sid = _busca(app)
    resp = client.post(
        f"/searches/{sid}/update", data=_form(profile_key="nao_existe"), headers=JSON
    )
    assert resp.status_code == 400 and resp.json()["ok"] is False


def test_update_em_json_devolve_o_topico_que_o_servidor_limpou(web):
    """Trocar o chat zera o topico: o JS precisa saber para nao mostrar o
    numero antigo no campo."""
    client, app = web
    sid = _busca(app, telegram_topic_id=12, chat_id="-100111")
    corpo = client.post(
        f"/searches/{sid}/update",
        data=_form(chat_id="-100888", telegram_topic_id="12"),
        headers=JSON,
    ).json()
    assert corpo["ok"] is True
    assert corpo["busca"]["topico"] == ""


def test_toggle_em_json_pausa_e_retoma(web):
    client, app = web
    sid = _busca(app)
    pausada = client.post(f"/searches/{sid}/toggle", headers=JSON).json()
    assert pausada["ok"] is True and pausada["msg"] == "Busca pausada."
    assert pausada["busca"]["pausada"] is True
    assert pausada["busca"]["estado"] == "pausada"
    assert pausada["busca"]["texto"] == "pausada"
    retomada = client.post(f"/searches/{sid}/toggle", headers=JSON).json()
    assert retomada["busca"]["pausada"] is False
    assert retomada["busca"]["estado"] == "ativa"


def test_toggle_sem_json_continua_redirecionando(web):
    client, app = web
    sid = _busca(app)
    resp = client.post(f"/searches/{sid}/toggle", follow_redirects=False)
    assert resp.status_code == 303 and "msg=" in resp.headers["location"]


def test_toggle_em_json_de_busca_inexistente(web):
    client, _app = web
    resp = client.post("/searches/9999/toggle", headers=JSON)
    assert resp.status_code == 404 and resp.json()["ok"] is False


def test_retomar_busca_com_topico_nulo_nao_cria_topico(web, monkeypatch):
    """NULL tambem e a escolha "herda o global": retomar nao decide por ele."""
    import app.api.routes as rotas

    def nao_deve(*a, **k):
        raise AssertionError("toggle nao cria topico")

    monkeypatch.setattr(rotas, "criar_topico", nao_deve)
    client, app = web
    with app.state.sf() as s:
        set_setting(s, "telegram_token", "T")
        set_setting(s, "telegram_chat_id", "-100999")
        s.commit()
    sid = _busca(app, active=False)
    client.post(f"/searches/{sid}/toggle", headers=JSON)
    with app.state.sf() as s:
        assert s.get(Search, sid).telegram_topic_id is None


# ------------------------------------------------------ alertas dos 7 dias


def test_alertas_de_7_dias_contam_so_enviados_dentro_da_janela(web):
    client, app = web
    agora = utcnow()
    with app.state.sf() as s:
        a = make_search(s, name="busca com alertas")
        b = make_search(s, name="busca sem alertas")
        for status, dias in [
            ("sent", 1),
            ("sent", 6),
            ("sent", 8),  # 8: fora
            ("pending", 0),
            ("failed", 1),  # nao
            ("delivery_unknown", 1),
            ("filtered", 1),
        ]:
            anuncio = make_listing(s, a)
            s.add(
                Notification(
                    listing_id=anuncio.id,
                    search_id=a.id,
                    chat_id="-1",
                    reason="new",
                    text="x",
                    status=status,
                    sent_at=agora - timedelta(days=dias),
                )
            )
        s.commit()
        a_id, b_id = a.id, b.id
    with app.state.sf() as s:
        contagem = alertas_7_dias(s)
    assert contagem == {a_id: 2}
    assert b_id not in contagem
    pagina = client.get("/searches").text
    assert "2 alertas · 7 dias" in pagina
    assert "0 alertas · 7 dias" in pagina


def test_um_alerta_fica_no_singular(web):
    client, app = web
    with app.state.sf() as s:
        a = make_search(s)
        anuncio = make_listing(s, a)
        s.add(
            Notification(
                listing_id=anuncio.id,
                search_id=a.id,
                chat_id="-1",
                reason="new",
                text="x",
                status="sent",
                sent_at=utcnow(),
            )
        )
        s.commit()
    assert "1 alerta · 7 dias" in client.get("/searches").text


# ------------------------------------------------------------ a pagina nova


def test_pagina_escreve_o_estado_so_quando_nao_e_o_normal(web):
    client, app = web
    _busca(app, name="normal")
    _busca(app, name="parada", active=False)
    _busca(app, name="travada", blocked_until=utcnow() + timedelta(minutes=40), block_level=1)
    _busca(app, name="primeira", baseline_done=False)
    _busca(app, name="so coleta", notify_enabled=False)
    pagina = client.get("/searches").text
    assert ">pausada<" in pagina
    assert "bloqueada até " in pagina
    assert "baseline em andamento" in pagina
    assert re.search(r'class="b-estado sensor">sensor', pagina)
    # normal: sem texto (so o "alertando" para leitor de tela)
    assert '<span class="vis-oculto b-sr">alertando</span>' in pagina
    assert pagina.count("alertando") == 1
    # o estado fora do normal leva a dica do glossario
    assert str(escape(DICAS["baseline"])) in pagina


def test_pagina_tem_noscript_com_salvar_dicas_e_pausar_por_formulario(web):
    client, app = web
    sid = _busca(app, name="uma busca")
    pagina = client.get("/searches").text
    assert ('<noscript><button type="submit" class="primario">Salvar</button></noscript>') in pagina
    assert f'action="/searches/{sid}/update" class="editar"' in pagina
    assert f'action="/searches/{sid}/toggle" class="b-pausar-form"' in pagina
    assert f'formaction="/searches/{sid}/rebaseline"' in pagina
    for chave in (
        "teto",
        "score_min",
        "margem",
        "intervalo",
        "variantes",
        "regras",
        "grupo",
        "topico",
        "queda",
    ):
        assert DICAS[chave] in pagina, chave
    # acessibilidade da linha: nome e "abrir" controlam o editor
    assert f'aria-controls="det-{sid}"' in pagina
    assert 'aria-expanded="false"' in pagina
    assert 'role="status"' in pagina


def test_botao_padrao_do_enter_no_editor_e_o_salvar_e_nao_o_baseline(web):
    """O Enter dispara o PRIMEIRO submit do formulario: tem de ser o Salvar."""
    client, app = web
    _busca(app)
    pagina = client.get("/searches").text
    editor = pagina.split('class="editar"')[1].split("</form>")[0]
    primeiro = re.search(r'<button[^>]*type="submit"[^>]*>', editor).group(0)
    assert "formaction" not in primeiro


def test_radio_do_topico_so_aparece_com_topico_proprio(web):
    client, app = web
    _busca(app, name="sem topico")
    pagina = client.get("/searches").text
    assert '<fieldset class="opcoes-topico" hidden>' in pagina
    _busca(app, name="com topico", telegram_topic_id=42, chat_id="-100500")
    pagina = client.get("/searches").text
    li = pagina.split('data-nome="com topico"')[1].split("</li>")[0]
    assert '<fieldset class="opcoes-topico">' in li
    assert 'name="topico" value="arquivar"' in li
    assert 'name="topico" value="apagar"' in li


def test_radio_do_topico_some_quando_o_topico_e_o_global(web):
    """`_topico_a_fechar` nunca fecha o topico global: oferecer a escolha seria
    prometer o que o servidor nao faz."""
    client, app = web
    with app.state.sf() as s:
        set_setting(s, "telegram_chat_id", "-100999")
        set_setting(s, "telegram_topic_id", "7")
        s.commit()
    _busca(app, name="no global", telegram_topic_id=7)
    li = client.get("/searches").text.split('data-nome="no global"')[1].split("</li>")[0]
    assert '<fieldset class="opcoes-topico" hidden>' in li


def test_textos_aprovados_da_zona_de_perigo(web):
    client, app = web
    _busca(app, name="x", telegram_topic_id=5, chat_id="-100500")
    pagina = client.get("/searches").text
    for frase in (
        "A busca para de rodar e sai desta lista. Nada é apagado:",
        "No Telegram, cada busca tem um tópico próprio no grupo",
        "Fechar o tópico (recomendado)",
        "O tópico desta busca some da lista do grupo no Telegram.",
        "Apaga o tópico e todas as mensagens dele no Telegram. Não tem volta.",
        "Apaga a busca de vez, junto com os anúncios que só ela via",
    ):
        assert frase in pagina, frase


def test_secao_arquivadas_so_existe_quando_ha_arquivadas(web):
    client, app = web
    _busca(app, name="viva")
    assert "Arquivadas (" not in client.get("/searches").text
    sid = _busca(app, name="velha", archived=True, active=False)
    pagina = client.get("/searches").text
    assert "Arquivadas (1)" in pagina
    assert f'action="/searches/{sid}/restaurar"' in pagina
    assert "Volta pausada. O tópico do Telegram é reaberto" in pagina
    # a arquivada nao entra na lista de buscas vivas
    assert 'data-nome="velha"' not in pagina


def test_versao_local_so_para_quem_nao_e_local_e_nao_tem_local(web):
    client, app = web
    origem = _busca(app, name="origem")
    pagina = client.get("/searches").text
    assert f'action="/searches/{origem}/local"' in pagina
    _busca(app, name="origem local", origem_id=origem, api_params='{"distance_in_km": "25"}')
    pagina = client.get("/searches").text
    assert f'action="/searches/{origem}/local"' not in pagina


def test_nova_busca_tem_a_caixa_de_versao_local_e_o_raio_padrao(web):
    client, _app = web
    pagina = client.get("/searches").text
    assert 'name="criar_local"' in pagina
    assert "Criar também a versão local" in pagina
    assert DICAS["busca_local"] in pagina
    assert re.search(r'name="raio_km"[^>]*value="25"', pagina)
    assert "Criar e validar" in pagina


def test_cada_campo_do_editor_tem_rotulo(web):
    """Acessibilidade: todo input/select do editor tem um <label for> certo."""
    client, app = web
    _busca(app)
    pagina = client.get("/searches").text
    editor = pagina.split('class="editar"')[1].split("</form>")[0]
    ids = re.findall(r'<(?:input|select)\b[^>]*\bid="([^"]+)"', editor)
    assert len(ids) >= 10
    for ident in ids:
        assert f'for="{ident}"' in editor, ident


# ---------------------------------------------------------------- restaurar


def _arquivada(app, **kw):
    return _busca(app, archived=True, active=False, **kw)


def _com_token(app):
    with app.state.sf() as s:
        set_setting(s, "telegram_token", "T")
        s.commit()


def test_restaurar_volta_pausada(web):
    client, app = web
    sid = _arquivada(app, name="velha")
    resp = client.post(f"/searches/{sid}/restaurar", follow_redirects=False)
    assert resp.status_code == 303
    assert "restaurada" in unquote_plus(resp.headers["location"])
    with app.state.sf() as s:
        busca = s.get(Search, sid)
        assert busca.archived is False and busca.active is False


def test_restaurar_reabre_o_topico_proprio(web, monkeypatch):
    import app.api.routes as rotas

    chamadas = []
    monkeypatch.setattr(rotas, "reabrir_topico", lambda *a, **k: chamadas.append(a) or REABERTO)
    client, app = web
    _com_token(app)
    sid = _arquivada(app, telegram_topic_id=42, chat_id="-100500")
    resp = client.post(f"/searches/{sid}/restaurar", follow_redirects=False)
    assert chamadas == [("T", "-100500", 42)]
    assert "Topico reaberto" in unquote_plus(resp.headers["location"])
    with app.state.sf() as s:
        assert s.get(Search, sid).telegram_topic_id == 42


def test_restaurar_com_topico_que_nao_existe_mais_cria_um_novo(web, monkeypatch):
    import app.api.routes as rotas

    monkeypatch.setattr(rotas, "reabrir_topico", lambda *a, **k: INEXISTENTE)
    monkeypatch.setattr(rotas, "chat_e_forum", lambda *a, **k: True)
    monkeypatch.setattr(rotas, "criar_topico", lambda *a, **k: 77)
    client, app = web
    _com_token(app)
    sid = _arquivada(app, telegram_topic_id=42, chat_id="-100500")
    resp = client.post(f"/searches/{sid}/restaurar", follow_redirects=False)
    assert "um novo foi criado" in unquote_plus(resp.headers["location"])
    with app.state.sf() as s:
        busca = s.get(Search, sid)
        assert busca.telegram_topic_id == 77
        assert busca.archived is False and busca.active is False


def test_restaurar_com_topico_inexistente_e_criacao_falha_mantem_a_restauracao(web, monkeypatch):
    import app.api.routes as rotas

    monkeypatch.setattr(rotas, "reabrir_topico", lambda *a, **k: INEXISTENTE)
    monkeypatch.setattr(rotas, "chat_e_forum", lambda *a, **k: True)
    monkeypatch.setattr(rotas, "criar_topico", lambda *a, **k: None)
    client, app = web
    _com_token(app)
    sid = _arquivada(app, telegram_topic_id=42, chat_id="-100500")
    resp = client.post(f"/searches/{sid}/restaurar", follow_redirects=False)
    assert "Criar topico" in unquote_plus(resp.headers["location"])
    with app.state.sf() as s:
        busca = s.get(Search, sid)
        assert busca.telegram_topic_id is None
        assert busca.archived is False and busca.active is False


def test_restaurar_com_falha_de_rede_restaura_mesmo_assim(web, monkeypatch):
    import app.api.routes as rotas

    monkeypatch.setattr(rotas, "reabrir_topico", lambda *a, **k: FALHOU)
    client, app = web
    _com_token(app)
    sid = _arquivada(app, telegram_topic_id=42, chat_id="-100500")
    resp = client.post(f"/searches/{sid}/restaurar", follow_redirects=False)
    assert "Nao deu para reabrir" in unquote_plus(resp.headers["location"])
    with app.state.sf() as s:
        busca = s.get(Search, sid)
        assert busca.archived is False
        assert busca.telegram_topic_id == 42  # nada se perde


def test_restaurar_com_excecao_na_rede_restaura_mesmo_assim(web, monkeypatch):
    import app.api.routes as rotas

    def explode(*a, **k):
        raise RuntimeError("rede caiu")

    monkeypatch.setattr(rotas, "reabrir_topico", explode)
    client, app = web
    _com_token(app)
    sid = _arquivada(app, telegram_topic_id=42, chat_id="-100500")
    resp = client.post(f"/searches/{sid}/restaurar", follow_redirects=False)
    assert resp.status_code == 303
    with app.state.sf() as s:
        assert s.get(Search, sid).archived is False


def test_restaurar_sem_topico_nao_chama_o_telegram(web, monkeypatch):
    import app.api.routes as rotas

    def nao_deve(*a, **k):
        raise AssertionError("nao ha topico para reabrir")

    monkeypatch.setattr(rotas, "reabrir_topico", nao_deve)
    client, app = web
    sid = _arquivada(app)
    client.post(f"/searches/{sid}/restaurar")
    with app.state.sf() as s:
        assert s.get(Search, sid).archived is False


def test_restaurar_busca_que_nao_esta_arquivada_ou_nao_existe(web):
    client, app = web
    viva = _busca(app, name="viva")
    for sid in (viva, 9999):
        resp = client.post(f"/searches/{sid}/restaurar", follow_redirects=False)
        assert resp.status_code == 303
        assert "nao encontrada" in unquote_plus(resp.headers["location"])


def test_restaurar_local_com_origem_arquivada_e_recusado(web):
    """A familia avisa um anuncio uma vez so: local viva sem origem viva
    quebraria isso. Recusa com a causa na mensagem."""
    client, app = web
    origem = _arquivada(app, name="origem")
    local = _arquivada(app, name="local", origem_id=origem, api_params='{"distance_in_km": "25"}')
    resp = client.post(f"/searches/{local}/restaurar", follow_redirects=False)
    assert "origem esta arquivada" in unquote_plus(resp.headers["location"])
    with app.state.sf() as s:
        assert s.get(Search, local).archived is True
    # restaurando a origem primeiro, a local passa
    client.post(f"/searches/{origem}/restaurar")
    client.post(f"/searches/{local}/restaurar")
    with app.state.sf() as s:
        assert s.get(Search, local).archived is False


def test_restaurar_local_quando_a_origem_ja_tem_outra_local_viva(web):
    client, app = web
    origem = _busca(app, name="origem")
    _busca(app, name="local nova", origem_id=origem, api_params='{"distance_in_km": "25"}')
    antiga = _arquivada(
        app, name="local antiga", origem_id=origem, api_params='{"distance_in_km": "25"}'
    )
    resp = client.post(f"/searches/{antiga}/restaurar", follow_redirects=False)
    assert "outra versao local" in unquote_plus(resp.headers["location"])
    with app.state.sf() as s:
        assert s.get(Search, antiga).archived is True


# ------------------------------------------------- Nova busca + versao local


def test_criar_com_criar_local_cria_as_duas(web):
    client, app = web
    resp = _create(client, app, criar_local="on", raio_km="40", teto_eur="300")
    assert resp.status_code == 303
    with app.state.sf() as s:
        buscas = s.query(Search).order_by(Search.id).all()
        assert len(buscas) == 2
        principal, local = buscas
        assert local.origem_id == principal.id
        assert local.name == "iphone 13 pro · Cáceres"
        assert local.teto_eur == 300 == principal.teto_eur
        assert local.interval_minutes == 30
        assert '"distance_in_km": "40"' in local.api_params
        assert principal.origem_id is None
    msg = unquote_plus(resp.headers["location"])
    assert "Busca criada" in msg and "Busca local criada (40 km)" in msg


def test_criar_sem_criar_local_nao_cria_a_local(web):
    client, app = web
    _create(client, app)
    with app.state.sf() as s:
        assert s.query(Search).count() == 1


def test_criar_local_usa_o_raio_padrao_quando_o_campo_nao_vem(web):
    client, app = web
    _create(client, app, criar_local="on")
    with app.state.sf() as s:
        local = s.query(Search).filter(Search.origem_id.is_not(None)).one()
        assert '"distance_in_km": "25"' in local.api_params


def test_falha_da_local_mantem_a_principal_e_diz_o_que_faltou(web):
    class _QuebraNaLocal(FakeWallapopClient):
        def search_page(self, params, next_page=None):
            if "distance_in_km" in params:
                raise WallapopError("a API recusou")
            return super().search_page(params, next_page)

    client, app = web
    app.state.client_factory = lambda: _QuebraNaLocal(pages=[[item("x1"), item("x2")]])
    resp = client.post(
        "/searches",
        data={
            "name": "iphone",
            "url": URL,
            "chat_id": "",
            "min_score": "70",
            "interval_minutes": "5",
            "price_drop_pct": "10",
            "profile_key": "iphone",
            "criar_local": "on",
            "raio_km": "30",
        },
        follow_redirects=False,
    )
    assert resp.status_code == 303
    msg = unquote_plus(resp.headers["location"])
    assert "Busca criada" in msg
    assert "versao local nao foi criada" in msg and "a API recusou" in msg
    with app.state.sf() as s:
        [unica] = s.query(Search).all()
        assert unica.origem_id is None


def test_raio_invalido_com_criar_local_recusa_antes_de_gravar(web):
    client, app = web
    resp = _create(client, app, criar_local="on", raio_km="0")
    assert "Raio invalido" in unquote_plus(resp.headers["location"])
    with app.state.sf() as s:
        assert s.query(Search).count() == 0
