"""Searches page: inline JSON actions and what each row shows."""

import re
from datetime import timedelta

import pytest
from markupsafe import escape

from app.api.glossario import DICAS
from app.api.routes import alertas_7_dias
from app.db import utcnow
from app.models import Notification, Search
from app.settings_store import set_setting
from tests.factories import make_listing, make_search
from tests.test_api_searches import _busca

JSON = {"Accept": "application/json"}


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
    assert corpo["busca"]["resumo"] == "paga até 300 €"
    assert corpo["busca"]["estado"] == "ativa"
    assert corpo["busca"]["alertas_texto"] == "0 alertas em 7 dias"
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
    """Without JSON the server rounds silently (tests above); with JSON the page
    shows what was typed, so refusing is the only honest answer."""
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
    """Without the header nothing changed: 303 redirect and clamped value."""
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
    """Changing the chat clears the topic: the JS needs to know so it does not
    show the old number in the field."""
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
    """NULL is also the "inherit the global" choice: resuming does not decide for it."""
    from app.api import rotas_topicos

    def nao_deve(*a, **k):
        raise AssertionError("toggle nao cria topico")

    monkeypatch.setattr(rotas_topicos, "criar_topico", nao_deve)
    client, app = web
    with app.state.sf() as s:
        set_setting(s, "telegram_token", "T")
        set_setting(s, "telegram_chat_id", "-100999")
        s.commit()
    sid = _busca(app, active=False)
    client.post(f"/searches/{sid}/toggle", headers=JSON)
    with app.state.sf() as s:
        assert s.get(Search, sid).telegram_topic_id is None


# ------------------------------------------------------ alerts of the last 7 days


def test_alertas_de_7_dias_contam_so_enviados_dentro_da_janela(web):
    client, app = web
    agora = utcnow()
    with app.state.sf() as s:
        a = make_search(s, name="busca com alertas")
        b = make_search(s, name="busca sem alertas")
        for status, dias in [
            ("sent", 1),
            ("sent", 6),
            ("sent", 8),  # 8: outside
            ("pending", 0),
            ("failed", 1),  # no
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
    assert "2 alertas em 7 dias" in pagina
    assert "0 alertas em 7 dias" in pagina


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
    assert "1 alerta em 7 dias" in client.get("/searches").text


# ------------------------------------------------------------ the page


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
    assert "primeira leitura em andamento" in pagina
    assert re.search(r'class="b-estado sensor">só coleta preços', pagina)
    # normal: no text (only "alertando" for screen readers)
    assert '<span class="vis-oculto b-sr">alertando</span>' in pagina
    assert pagina.count("alertando") == 1
    # a non-normal state carries the glossary hint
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
        "modelos",
        "regras",
        "grupo",
        "topico",
        "queda",
    ):
        assert DICAS[chave] in pagina, chave
    # row accessibility: name and "abrir" control the editor
    assert f'aria-controls="det-{sid}"' in pagina
    assert 'aria-expanded="false"' in pagina
    assert 'role="status"' in pagina


def test_botao_padrao_do_enter_no_editor_e_o_salvar_e_nao_o_baseline(web):
    """Enter fires the form's first submit: it must be Save."""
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
    """`_topico_a_fechar` never closes the global topic: offering the choice
    would promise something the server does not do."""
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
    # the archived search is not in the live list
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
    assert "Incluir também anúncios sem envio perto de mim" in pagina
    assert "versão local" not in pagina
    assert DICAS["busca_local"] in pagina
    assert re.search(r'name="raio_km"[^>]*value="25"', pagina)
    assert "Criar e validar" in pagina


def test_cada_campo_do_editor_tem_rotulo(web):
    """Accessibility: every editor input/select has a matching <label for>."""
    client, app = web
    _busca(app)
    pagina = client.get("/searches").text
    editor = pagina.split('class="editar"')[1].split("</form>")[0]
    ids = re.findall(r'<(?:input|select)\b[^>]*\bid="([^"]+)"', editor)
    assert len(ids) >= 10
    for ident in ids:
        assert f'for="{ident}"' in editor, ident
