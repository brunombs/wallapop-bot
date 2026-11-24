import os
import re
import logging
from datetime import timedelta
from pathlib import Path
from unittest import mock

import pytest
from sqlalchemy import event

from app.ai.providers import AllProvidersExhausted, MalformedResponse
from app import limites
from app.db import utcnow
from app.models import Notification
from app.settings_store import get_setting, set_setting, set_settings


def _texto(html: str) -> str:
    """O texto visivel da pagina, sem tags e com espacos colapsados: os
    numeros moram em cartoes (rotulo e valor em elementos separados)."""
    return " ".join(re.sub(r"<[^>]+>", " ", html).split())


def test_pagina_sistema_renderiza(web):
    client, _app = web
    page = client.get("/system")
    assert page.status_code == 200
    assert "Telegram" in page.text
    assert "Fila pendente" in page.text


def test_pagina_sistema_mostra_cota_de_vendedores_e_filas(web):
    """O operador ve a cota e as filas que podem atrasar um alerta."""
    client, app = web
    with app.state.sf() as s:
        limites.registrar_consumo(s, vendedores=800)
        s.add_all([
            Notification(chat_id="-1", reason="new", text="espera",
                         status="waiting_seller"),
            Notification(chat_id="-1", reason="new", text="pendente",
                         status="pending",
                         created_at=utcnow() - timedelta(seconds=65)),
            Notification(chat_id="-1", reason="new", text="incerto",
                         status="delivery_unknown"),
        ])
        s.commit()

    page = client.get("/system")

    assert "Cota de vendedores hoje 800/1200" in _texto(page.text)
    assert "Reserva para alertas 400" in _texto(page.text)
    assert "Aguardando vendedor 1" in _texto(page.text)
    assert "Pendente mais antigo 1 min" in _texto(page.text)
    assert "Envios incertos 1" in _texto(page.text)


def test_pagina_sistema_mostra_cota_de_vendedores_desligada(web):
    """Desligar a coleta no painel nao aparece como um limite fantasma."""
    client, app = web
    with app.state.sf() as s:
        limites.definir_teto(s, limites.CHAVE_VENDEDORES_DIA, 0)
        s.commit()

    page = client.get("/system")

    assert "Cota de vendedores hoje 0/0" in _texto(page.text)


def test_salvar_telegram_preserva_token_quando_em_branco(web):
    client, app = web
    client.post("/system/telegram", data={"telegram_token": "111:aaa",
                                          "error_chat_id": "-9"})
    client.post("/system/telegram", data={"telegram_token": "",
                                          "error_chat_id": "-8"})
    with app.state.sf() as s:
        assert get_setting(s, "telegram_token") == "111:aaa"
        assert get_setting(s, "error_chat_id") == "-8"


def test_botao_de_teste_usa_token_salvo(web):
    client, app = web
    calls = []
    app.state.send_test_fn = lambda token, chat: (calls.append((token, chat))
                                                  or (True, "ok"))
    with app.state.sf() as s:
        set_setting(s, "telegram_token", "tok")
        set_setting(s, "error_chat_id", "-9")
        s.commit()
    resp = client.post("/system/telegram/test", data={"chat_id": ""},
                       follow_redirects=False)
    assert resp.status_code == 303
    assert calls == [("tok", "-9")]


def test_backup_manual(web):
    client, app = web
    resp = client.post("/system/backup", follow_redirects=False)
    assert resp.status_code == 303
    backups = list(Path(app.state.cfg.backup_dir).glob("wallapop-*.db"))
    assert len(backups) == 1
    page = client.get("/system")
    assert backups[0].name in page.text


def test_avisos_ops_renderizam_sem_escape_duplo(web):
    client, app = web
    from app.telegram import notify_ops
    with app.state.sf() as s:
        set_setting(s, "error_chat_id", "-9")
        notify_ops(s, "erro <class 'ConnectionError'>")
        s.commit()
    page = client.get("/system")
    assert "&lt;class" in page.text
    assert "&amp;lt;" not in page.text


@pytest.mark.parametrize("action, expected", [
    ("mark_sent", "sent"),
    ("retry", "pending"),
])
def test_system_resolve_envio_incerto(web, action, expected):
    """A escolha do operador leva cada entrega incerta ao estado correto."""
    client, app = web
    with app.state.sf() as s:
        row = Notification(chat_id="-1", reason="new", text="x",
                           status="delivery_unknown")
        s.add(row)
        s.commit()
        notification_id = row.id

    response = client.post(
        f"/system/notifications/{notification_id}/resolve",
        data={"action": action}, follow_redirects=False)

    assert response.status_code == 303
    with app.state.sf() as s:
        assert s.get(Notification, notification_id).status == expected


def test_system_registra_resolucao_de_envio_incerto_sem_texto(web, caplog):
    """A acao manual entra na mesma trilha de correlacao sem vazar payload."""
    client, app = web
    with app.state.sf() as s:
        row = Notification(chat_id="-1", reason="new", text="dado-pessoal",
                           status="delivery_unknown")
        s.add(row)
        s.commit()
        notification_id = row.id

    with caplog.at_level(logging.INFO, logger="app.api.routes"):
        response = client.post(
            f"/system/notifications/{notification_id}/resolve",
            data={"action": "mark_sent"}, follow_redirects=False)

    assert response.status_code == 303
    assert (f"notification_id={notification_id} status=sent seller_result=None "
            "telegram_message_id=None") in caplog.text
    assert "dado-pessoal" not in caplog.text


@pytest.mark.parametrize("status, action, expected_status, expected_code", [
    ("pending", "mark_sent", "pending", 409),
    ("delivery_unknown", "invalid", "delivery_unknown", 400),
])
def test_system_rejeita_resolucao_invalida_sem_mudar_notificacao(
        web, status, action, expected_status, expected_code):
    """Apenas entregas incertas aceitam as duas acoes explicitas."""
    client, app = web
    with app.state.sf() as s:
        row = Notification(chat_id="-1", reason="new", text="x", status=status,
                           error="erro anterior")
        s.add(row)
        s.commit()
        notification_id = row.id

    response = client.post(
        f"/system/notifications/{notification_id}/resolve",
        data={"action": action}, follow_redirects=False)

    assert response.status_code == expected_code
    with app.state.sf() as s:
        row = s.get(Notification, notification_id)
        assert row.status == expected_status
        assert row.error == "erro anterior"


def test_pagina_sistema_mostra_acoes_apenas_para_envios_incerto(web):
    """A fila manual nao oferece reenvio para uma entrega que nao e incerta."""
    client, app = web
    with app.state.sf() as s:
        incerto = Notification(chat_id="-1", reason="new", text="incerto",
                               status="delivery_unknown")
        pendente = Notification(chat_id="-2", reason="new", text="pendente",
                                status="pending")
        s.add_all([incerto, pendente])
        s.commit()
        uncertain_id = incerto.id
        pending_id = pendente.id

    page = client.get("/system")

    assert page.status_code == 200
    assert f"/system/notifications/{uncertain_id}/resolve" in page.text
    assert f"/system/notifications/{pending_id}/resolve" not in page.text


# ------------------------------------------------------- config de IA (painel)

def test_pagina_sistema_mostra_procedencia_dos_campos_de_ia(web):
    client, app = web
    with app.state.sf() as s:
        set_settings(s, {"gemini_api_key": "chave-no-painel"})
    with mock.patch.dict(os.environ, {"GROQ_API_KEY": "do-env"}, clear=True):
        page = client.get("/system")
    assert page.status_code == 200
    assert "salvo aqui" in page.text
    assert "vem do .env" in page.text
    assert "padrao do codigo" in page.text


def test_pagina_sistema_mostra_nao_definido_quando_ninguem_configurou_a_ia(web):
    client, _app = web
    with mock.patch.dict(os.environ, {}, clear=True):
        page = client.get("/system")
    assert "nao definido" in page.text


def test_salvar_ia_grava_em_commit_unico(web):
    client, app = web
    commits = []

    def _on_commit(_s):
        commits.append(1)

    event.listen(app.state.sf, "after_commit", _on_commit)
    try:
        client.post("/system/ia", data={
            "gemini_api_key": "chave-gemini",
            "gemini_analyze_models": "gemini-3.5-flash-lite:500:4",
            "gemini_confirm_models": "gemini-3.6-flash:20:12",
            "groq_api_key": "chave-groq",
            "groq_model": "openai/gpt-oss-120b",
            "groq_daily_budget": "900",
            "groq_min_interval": "2.5",
            "center_lat": "41.3874",
            "center_lon": "2.1686",
        }, follow_redirects=False)
    finally:
        event.remove(app.state.sf, "after_commit", _on_commit)
    assert commits == [1]
    with app.state.sf() as s:
        assert get_setting(s, "gemini_api_key") == "chave-gemini"
        assert get_setting(s, "gemini_analyze_models") == "gemini-3.5-flash-lite:500:4"
        assert get_setting(s, "center_lat") == "41.3874"
        # "900" e "openai/gpt-oss-120b" sao os valores que ja valiam: gravar
        # promoveria o campo a "salvo aqui" sem ninguem ter mudado nada
        assert get_setting(s, "groq_daily_budget") == ""
        assert get_setting(s, "groq_model") == ""


def test_salvar_ia_chave_em_branco_nao_apaga_valor_salvo(web):
    client, app = web
    client.post("/system/ia", data={"gemini_api_key": "primeira-chave"})
    client.post("/system/ia", data={"gemini_api_key": ""})
    with app.state.sf() as s:
        assert get_setting(s, "gemini_api_key") == "primeira-chave"


def test_salvar_ia_checkbox_remove_chave_salva(web):
    client, app = web
    client.post("/system/ia", data={"gemini_api_key": "alguma-chave"})
    client.post("/system/ia", data={"limpar_gemini_api_key": "on"})
    with app.state.sf() as s:
        assert get_setting(s, "gemini_api_key") == ""


def test_salvar_ia_cadeia_invalida_nao_grava(web):
    client, app = web
    resp = client.post("/system/ia", data={
        "gemini_analyze_models": "modelo-sem-rpd-nem-intervalo",
    }, follow_redirects=False)
    assert resp.status_code == 303
    assert "Erro" in resp.headers["location"]
    with app.state.sf() as s:
        assert get_setting(s, "gemini_analyze_models") == ""


def test_salvar_ia_aceita_um_modelo_por_linha(web):
    """O campo de uma linha so mostrava 60 caracteres: em 23/11/2026 o dono
    trocou o intervalo do ultimo Gemma e nao viu o do meio. A caixa aceita
    um modelo por linha e grava no formato de sempre, com virgula."""
    client, app = web
    client.post("/system/ia", data={
        "gemini_analyze_models": "a:500:4:minimal,\n b:14400:15\n\n",
    })
    with app.state.sf() as s:
        assert get_setting(s, "gemini_analyze_models") == "a:500:4:minimal,b:14400:15"


def test_painel_mostra_a_cadeia_um_modelo_por_linha(web):
    client, app = web
    client.post("/system/ia", data={"gemini_analyze_models": "a:500:4,b:20:12"})
    pagina = client.get("/system").text
    assert "a:500:4,\nb:20:12" in pagina


def test_salvar_ia_rejeita_numero_invalido(web):
    client, app = web
    resp = client.post("/system/ia", data={"groq_daily_budget": "muitos"},
                       follow_redirects=False)
    assert "Erro" in resp.headers["location"]
    with app.state.sf() as s:
        assert get_setting(s, "groq_daily_budget") == ""


def test_salvar_ia_rejeita_coordenada_invalida(web):
    client, app = web
    for campo, valor in (("center_lat", "abc"), ("center_lat", "120"),
                         ("center_lon", "-200"), ("groq_min_interval", "x")):
        resp = client.post("/system/ia", data={campo: valor},
                           follow_redirects=False)
        assert "Erro" in resp.headers["location"], (campo, valor)
    with app.state.sf() as s:
        assert get_setting(s, "center_lat") == ""
        assert get_setting(s, "center_lon") == ""
        assert get_setting(s, "groq_min_interval") == ""


def test_salvar_ia_so_grava_o_que_mudou(web):
    client, app = web
    cfg = app.state.cfg
    # formulario devolvido inteiro, com os valores efetivos, e so o centro
    # alterado: os demais campos nao podem virar "salvo aqui"
    client.post("/system/ia", data={
        "gemini_analyze_models": cfg.gemini_analyze_models,
        "gemini_confirm_models": cfg.gemini_confirm_models,
        "groq_model": cfg.groq_model,
        "groq_daily_budget": str(cfg.groq_daily_budget),
        "groq_min_interval": str(cfg.groq_min_interval),
        "center_lat": "41.3874",
        "center_lon": cfg.center_lon,
    }, follow_redirects=False)
    with app.state.sf() as s:
        assert get_setting(s, "center_lat") == "41.3874"
        assert get_setting(s, "gemini_analyze_models") == ""
        assert get_setting(s, "groq_model") == ""
    with mock.patch.dict(os.environ, {}, clear=True):
        page = client.get("/system")
    assert page.text.count("salvo aqui") == 1


def test_salvar_ia_campo_ausente_nao_apaga_o_salvo(web):
    client, app = web
    client.post("/system/ia", data={"groq_model": "modelo-escolhido"})
    client.post("/system/ia", data={"center_lat": "41.3874"})  # sem groq_model
    with app.state.sf() as s:
        assert get_setting(s, "groq_model") == "modelo-escolhido"


class _FakePool:
    def __init__(self, chain=None, result=None, error=None):
        # o teste tem que gastar a cadeia barata (500 rpd), nao a de confirmacao
        self.chain_analyze = [object()] if chain is None else chain
        self.chain_confirm = [object()]
        self._result = result
        self._error = error
        self.calls = []

    def complete_json(self, chain, system, user):
        self.calls.append(chain)
        if self._error:
            raise self._error
        return self._result


def test_ia_test_endpoint_ok_diz_quem_respondeu(web):
    client, app = web
    pool = _FakePool(result=({"ok": True}, "gemini-3.6-flash"))
    app.state.ia_pool_fn = lambda: pool
    resp = client.post("/system/ia/test", follow_redirects=False)
    assert resp.status_code == 303
    assert "gemini-3.6-flash" in resp.headers["location"]
    # cadeia de analise: a de confirmacao tem 20 rpd, e cada clique conta 1 uso
    # em cada modelo da cadeia mesmo quando o provedor recusa
    assert pool.calls == [pool.chain_analyze]


def test_ia_test_endpoint_cota_esgotada(web):
    client, app = web
    app.state.ia_pool_fn = lambda: _FakePool(
        error=AllProvidersExhausted("nenhum modelo de IA disponivel agora"))
    resp = client.post("/system/ia/test", follow_redirects=False)
    assert resp.status_code == 303
    assert "cota" in resp.headers["location"]


def test_ia_test_endpoint_chave_invalida_nao_diz_cota(web):
    client, app = web
    erro = AllProvidersExhausted(
        "nenhum modelo de IA disponivel agora",
        motivos={"gemini-3.5-flash-lite": ("provedor", "HTTP 401")})
    app.state.ia_pool_fn = lambda: _FakePool(error=erro)
    resp = client.post("/system/ia/test", follow_redirects=False)
    destino = resp.headers["location"]
    assert "401" in destino
    assert "cota" not in destino


def test_ia_test_endpoint_tem_cooldown_para_nao_queimar_cota(web):
    client, app = web
    pool = _FakePool(result=({"ok": True}, "gemini-3.6-flash"))
    app.state.ia_pool_fn = lambda: pool
    client.post("/system/ia/test", follow_redirects=False)
    resp = client.post("/system/ia/test", follow_redirects=False)
    assert "Espere" in resp.headers["location"]
    assert len(pool.calls) == 1
    app.state.ia_test_last = 0.0  # cooldown vencido
    client.post("/system/ia/test", follow_redirects=False)
    assert len(pool.calls) == 2


def test_system_mostra_as_cadeias_da_config_e_nao_um_pool_velho(web):
    """A tabela de uso sai da config que vale AGORA (banco por cima do .env).

    Antes ela lia o pool do worker, que so e reconstruido no ciclo seguinte:
    logo depois de trocar a cadeia, a pagina mostrava modelos que ninguem mais
    chama. Nem o pool do worker nem o do startup podem aparecer.
    """
    client, app = web

    class _WorkerFalso:
        pool = type("P", (), {"quotas_today": lambda self: [
            {"model": "modelo-do-worker-velho", "used": 1, "rpd": 500}]})()
        last_loop_at = None

        def is_alive(self):
            return True

    app.state.worker = _WorkerFalso()
    app.state.pool = type("P", (), {"quotas_today": lambda self: [
        {"model": "modelo-do-startup", "used": 0, "rpd": 500}]})()
    with app.state.sf() as s:
        set_settings(s, {"gemini_api_key": "k",
                         "gemini_analyze_models": "modelo-recomposto:500:4"})
    page = client.get("/system")
    assert "modelo-recomposto" in page.text
    assert "modelo-do-worker-velho" not in page.text
    assert "modelo-do-startup" not in page.text


def test_tabela_de_uso_so_lista_modelos_das_cadeias_em_uso(web):
    """Modelo que so sobrou em `provider_state` (cadeia antiga) nao aparece;
    o Groq so entra quando tem chave."""
    from app.ai.providers import dia_da_cota
    from app.models import ProviderState

    client, app = web
    with app.state.sf() as s:
        set_settings(s, {"gemini_api_key": "k",
                         "gemini_analyze_models": "analise-a:500:4",
                         "gemini_confirm_models": "juiz-b:20:12:high",
                         "groq_api_key": ""})
        s.add(ProviderState(model="modelo-aposentado",
                            day=dia_da_cota("gemini"), used=33))
        s.add(ProviderState(model="analise-a", day=dia_da_cota("gemini"),
                            used=120))
        s.commit()
    with mock.patch.dict(os.environ, {}, clear=True):
        texto = _texto(client.get("/system").text)
    assert "modelo-aposentado" not in texto
    assert "analise-a" in texto and "120/500" in texto
    assert "juiz-b" in texto and "0/20" in texto
    assert app.state.cfg.groq_model not in texto
    with app.state.sf() as s:
        set_settings(s, {"groq_api_key": "chave-groq"})
    with mock.patch.dict(os.environ, {}, clear=True):
        texto = _texto(client.get("/system").text)
    assert app.state.cfg.groq_model in texto


def test_status_usa_a_mesma_tabela_das_cadeias(web):
    from app.ai.providers import dia_da_cota
    from app.models import ProviderState

    client, app = web
    with app.state.sf() as s:
        set_settings(s, {"gemini_api_key": "k",
                         "gemini_analyze_models": "analise-a:500:4",
                         "gemini_confirm_models": "juiz-b:20:12"})
        s.add(ProviderState(model="modelo-aposentado",
                            day=dia_da_cota("gemini"), used=33))
        s.commit()
    page = client.get("/status").text
    assert "analise-a" in page and "juiz-b" in page
    assert "modelo-aposentado" not in page


def test_pagina_mostra_os_segredos_em_texto(web):
    """Nada oculto (fase de desenvolvimento, painel atras do Tailscale): a
    chave e o token aparecem inteiros, com a procedencia."""
    client, app = web
    with app.state.sf() as s:
        set_settings(s, {"gemini_api_key": "AIza-chave-visivel",
                         "groq_api_key": "gsk-chave-visivel"})
        set_setting(s, "telegram_token", "123:token-visivel")
        s.commit()
    page = client.get("/system").text
    assert 'value="AIza-chave-visivel"' in page
    assert 'value="gsk-chave-visivel"' in page
    assert 'value="123:token-visivel"' in page
    assert "deixe vazio para manter" not in page


def test_salvar_telegram_nao_toca_em_campo_de_outra_secao(web):
    """Cada secao do /system tem o proprio formulario: o Salvar do bot nao
    manda (e nao pode apagar) os campos do chat de ops."""
    client, app = web
    with app.state.sf() as s:
        set_setting(s, "error_chat_id", "-100ops")
        set_setting(s, "error_topic_id", "7")
        s.commit()
    resp = client.post("/system/telegram", data={"telegram_chat_id": "-100main"},
                       follow_redirects=False)
    with app.state.sf() as s:
        assert get_setting(s, "telegram_chat_id") == "-100main"
        assert get_setting(s, "error_chat_id") == "-100ops"
        assert get_setting(s, "error_topic_id") == "7"
    assert "chat do forum principal" in resp.headers["location"].replace("%20", " ")


def test_pagina_desatualizada_nao_regrava_campo_que_o_dono_nao_tocou(web):
    """Caso real de 23/11/2026: o Salvar de uma aba antiga regravou os
    topicos de ops com os valores velhos. Campo cujo valor e igual ao que a
    pagina mostrou ao abrir (`orig_*`) nao e gravado."""
    client, app = web
    with app.state.sf() as s:
        set_setting(s, "error_topic_id", "7")  # gravado depois de a aba abrir
        s.commit()
    client.post("/system/telegram", data={
        "error_chat_id": "-100ops", "orig_error_chat_id": "",
        "error_topic_id": "2", "orig_error_topic_id": "2",
        "rotina_topic_id": "3", "orig_rotina_topic_id": "3"})
    with app.state.sf() as s:
        assert get_setting(s, "error_chat_id") == "-100ops"
        assert get_setting(s, "error_topic_id") == "7"
        assert get_setting(s, "rotina_topic_id") == ""


def test_salvar_ia_ignora_campo_intocado_e_diz_o_que_salvou(web):
    client, app = web
    with app.state.sf() as s:
        set_settings(s, {"center_lat": "41.0"})  # gravado depois de a aba abrir
    resp = client.post("/system/ia", data={
        "gemini_api_key": "chave-nova", "orig_gemini_api_key": "",
        "gemini_analyze_models": "a:500:4,\nb:20:12",
        "orig_gemini_analyze_models": "a:500:4,b:20:12",
        "center_lat": "40.4168", "orig_center_lat": "40.4168",
    }, follow_redirects=False)
    with app.state.sf() as s:
        assert get_setting(s, "gemini_api_key") == "chave-nova"
        assert get_setting(s, "gemini_analyze_models") == ""
        assert get_setting(s, "center_lat") == "41.0"
    destino = resp.headers["location"].replace("%20", " ")
    assert "chave do Gemini" in destino
    assert "cadeia" not in destino and "latitude" not in destino


def test_cada_secao_tem_o_proprio_formulario(web):
    client, _app = web
    page = client.get("/system").text
    for secao in ("Gemini", "Groq", "Centro regional",
                  "Telegram: bot e grupo principal", "Telegram: chat de ops"):
        assert f'data-secao="{secao}"' in page
    # o token mora no formulario do bot, os topicos de ops no do chat de ops
    bot = page.split('data-secao="Telegram: bot e grupo principal"')[1].split("</form>")[0]
    ops = page.split('data-secao="Telegram: chat de ops"')[1].split("</form>")[0]
    assert 'name="telegram_token"' in bot and 'name="error_topic_id"' not in bot
    assert 'name="error_topic_id"' in ops and 'name="telegram_token"' not in ops
    gemini = page.split('data-secao="Gemini"')[1].split("</form>")[0]
    assert 'name="gemini_api_key"' in gemini and 'name="telegram_token"' not in gemini


def test_ia_test_endpoint_resposta_malformada(web):
    client, app = web
    app.state.ia_pool_fn = lambda: _FakePool(error=MalformedResponse("modelo-x"))
    resp = client.post("/system/ia/test", follow_redirects=False)
    assert resp.status_code == 303
    assert "modelo-x" in resp.headers["location"]


def test_ia_test_endpoint_sem_chaves_configuradas(web):
    client, app = web
    app.state.ia_pool_fn = lambda: _FakePool(chain=[])
    resp = client.post("/system/ia/test", follow_redirects=False)
    assert resp.status_code == 303
    assert "Configure" in resp.headers["location"]
