"""The /setup wizard: what each step saves, progress and entry points."""

import re
from dataclasses import replace

import httpx
import pytest
from fastapi.testclient import TestClient

from app import i18n, municipios
from app.api.main import create_app
from app.models import Search
from app.settings_store import get_setting, set_setting
from tests.conftest import token_csrf
from tests.factories import make_search
from tests.fakes import FakePool, FakeWallapopClient, item

LINHAS = """nome,provincia,lat,lon
Bilbao,Bizkaia,43.263,-2.935
"""
URL = "https://es.wallapop.com/search?keywords=iphone+13+pro"
TOKEN = "123456:AAbbCC_dd-ee"
CHAVE = "chave-gemini-secreta-9Z9Z"
PASSOS = ["regiao", "ia", "telegram", "busca"]


@pytest.fixture(autouse=True)
def lista(tmp_path, monkeypatch):
    csv = tmp_path / "municipios.csv"
    csv.write_text(LINHAS, encoding="utf-8")
    monkeypatch.setattr(municipios, "CAMINHO", csv)
    municipios.todos.cache_clear()
    yield
    municipios.todos.cache_clear()


def _telegram(request: httpx.Request) -> httpx.Response:
    if "recusado" in request.url.path:
        return httpx.Response(401, json={"ok": False, "error_code": 401})
    if request.url.path.endswith("/getMe"):
        return httpx.Response(200, json={"ok": True, "result": {"username": "meu_bot"}})
    chats = [
        {"id": -10, "type": "group", "title": "Grupo de avisos"},
        {"id": -100200, "type": "supergroup", "title": "Grupo de erros"},
    ]
    resultado = [
        {"update_id": i, "message": {"text": "/start", "chat": c}} for i, c in enumerate(chats, 1)
    ]
    return httpx.Response(200, json={"ok": True, "result": resultado})


@pytest.fixture
def painel(web):
    client, app = web
    app.state.client_factory = lambda: FakeWallapopClient(
        pages=[[item("x1", price=199.0), item("x2")]]
    )
    app.state.telegram_http = httpx.Client(transport=httpx.MockTransport(_telegram))
    enviados = []
    app.state.send_test_fn = lambda token, chat: enviados.append((token, chat)) or (True, "ok")
    app.state.enviados = enviados
    return client, app


def _lido(app, chave: str) -> str:
    with app.state.sf() as s:
        return get_setting(s, chave)


def _gravar(app, **valores):
    with app.state.sf() as s:
        for chave, valor in valores.items():
            set_setting(s, chave, valor)
        s.commit()


def _post(client, rota, /, **dados):
    return client.post(rota, data=dados, follow_redirects=False)


def _destino(resp) -> str:
    assert resp.status_code == 303, resp.text
    return resp.headers["location"].split("?")[0]


# ------------------------------------------------------------- step 1


def test_regiao_grava_idioma_e_cidade(painel):
    client, app = painel
    resp = _post(client, "/setup/regiao", idioma="pt-BR", centro_nome="Bilbao (Bizkaia)")
    assert _destino(resp) == "/setup/ia"
    assert _lido(app, "idioma") == "pt-BR"
    assert _lido(app, "centro_nome") == "Bilbao (Bizkaia)"
    assert _lido(app, "center_lat") == "43.263"
    assert _lido(app, "setup_passo") == "ia"


def test_idioma_vem_em_espanhol(painel, monkeypatch):
    monkeypatch.setattr(i18n, "PADRAO", "es")  # the product default
    client, _app = painel
    html = client.get("/setup/regiao").text
    assert re.search(r'<option value="es" selected', html)


@pytest.mark.parametrize(
    "dados", [{"idioma": "xx"}, {"idioma": "es", "centro_nome": "Atlantida (Nada)"}]
)
def test_regiao_invalida_nao_grava_nem_avanca(painel, dados):
    client, app = painel
    assert _destino(_post(client, "/setup/regiao", **dados)) == "/setup/regiao"
    assert _lido(app, "idioma") == ""
    assert _lido(app, "setup_passo") == ""


# ------------------------------------------------------------- step 2


def test_ia_salva_a_chave_e_avanca_sem_devolve_la(painel):
    client, app = painel
    resp = _post(
        client,
        "/setup/ia",
        acao="salvar",
        gemini_api_key=CHAVE,
        gemini_analyze_models="modelo-a:10:1",
    )
    assert _destino(resp) == "/setup/telegram"
    assert _lido(app, "gemini_api_key") == CHAVE
    assert _lido(app, "gemini_analyze_models") == "modelo-a:10:1"
    html = client.get("/setup/ia").text
    assert CHAVE not in html
    assert "…9Z9Z" in html


def test_ia_testar_salva_chama_a_ia_e_fica_no_passo(painel):
    client, app = painel
    app.state.ia_pool_fn = lambda: FakePool([{"ok": True}])
    resp = _post(client, "/setup/ia", acao="testar", gemini_api_key=CHAVE)
    assert _destino(resp) == "/setup/ia"
    assert "Teste%20OK" in resp.headers["location"]
    assert _lido(app, "gemini_api_key") == CHAVE
    assert _lido(app, "setup_passo") == ""


def test_ia_sem_chave_pede_para_colar_ou_pular(painel):
    client, app = painel
    resp = _post(client, "/setup/ia", acao="salvar", gemini_api_key="")
    assert _destino(resp) == "/setup/ia"
    assert _lido(app, "setup_passo") == ""


def test_ia_cadeia_invalida_nao_grava(painel):
    client, app = painel
    resp = _post(
        client, "/setup/ia", acao="salvar", gemini_api_key=CHAVE, gemini_analyze_models="lixo"
    )
    assert _destino(resp) == "/setup/ia"
    assert _lido(app, "gemini_api_key") == ""


# ------------------------------------------------------------- step 3


def test_telegram_testar_token_salva_e_diz_o_nome_do_bot(painel):
    client, app = painel
    resp = _post(client, "/setup/telegram", acao="testar_token", telegram_token=TOKEN)
    assert _destino(resp) == "/setup/telegram"
    assert "meu_bot" in resp.headers["location"]
    assert _lido(app, "telegram_token") == TOKEN
    html = client.get("/setup/telegram").text
    assert TOKEN not in html


def test_telegram_token_fora_do_formato_nao_grava(painel):
    client, app = painel
    resp = _post(client, "/setup/telegram", acao="testar_token", telegram_token="errado")
    assert "Erro" in resp.headers["location"]
    assert _lido(app, "telegram_token") == ""


def test_telegram_token_recusado_nao_substitui_o_que_vale(painel):
    client, app = painel
    _gravar(app, telegram_token=TOKEN)
    resp = _post(client, "/setup/telegram", acao="testar_token", telegram_token="1:recusado")
    assert "Erro" in resp.headers["location"]
    assert _lido(app, "telegram_token") == TOKEN


def test_telegram_detectar_lista_os_grupos(painel):
    client, app = painel
    resp = _post(client, "/setup/telegram", acao="detectar", telegram_token=TOKEN)
    assert _destino(resp) == "/setup/telegram"
    html = client.get("/setup/telegram").text
    assert "Grupo de avisos" in html and "Grupo de erros" in html
    assert 'value="-10"' in html and 'value="-100200"' in html


def test_trocar_o_token_esquece_os_grupos_do_bot_antigo(painel):
    client, app = painel
    _post(client, "/setup/telegram", acao="detectar", telegram_token=TOKEN)
    _post(client, "/setup/telegram", acao="testar_token", telegram_token="999:outro")
    assert "Grupo de avisos" not in client.get("/setup/telegram").text


@pytest.mark.parametrize("erros, esperado", [("", "-10"), ("-100200", "-100200")])
def test_telegram_grava_o_chat_de_avisos_e_o_de_erros(painel, erros, esperado):
    client, app = painel
    resp = _post(
        client,
        "/setup/telegram",
        acao="salvar",
        telegram_token=TOKEN,
        chat_id="-10",
        error_chat_id=erros,
    )
    assert _destino(resp) == "/setup/busca"
    assert _lido(app, "telegram_chat_id") == "-10"
    assert _lido(app, "error_chat_id") == esperado
    assert _lido(app, "setup_passo") == "busca"


def test_telegram_id_digitado_vence_o_da_lista(painel):
    client, app = painel
    _post(
        client,
        "/setup/telegram",
        acao="salvar",
        telegram_token=TOKEN,
        chat_id="-10",
        chat_id_manual="-777",
    )
    assert _lido(app, "telegram_chat_id") == "-777"


def test_telegram_sem_grupo_escolhido_nao_avanca(painel):
    client, app = painel
    resp = _post(client, "/setup/telegram", acao="salvar", telegram_token=TOKEN)
    assert _destino(resp) == "/setup/telegram"
    assert _lido(app, "setup_passo") == ""


def test_telegram_mensagem_de_teste_vai_para_o_chat_escolhido(painel):
    client, app = painel
    resp = _post(client, "/setup/telegram", acao="testar_chat", telegram_token=TOKEN, chat_id="-10")
    assert _destino(resp) == "/setup/telegram"
    assert app.state.enviados == [(TOKEN, "-10")]


# ------------------------------------------------------------- step 4


def _busca(**extra):
    return {"url": URL, "profile_key": "iphone", "teto_eur": "300", "name": "", **extra}


def _buscas(app) -> list[Search]:
    with app.state.sf() as s:
        return s.query(Search).all()


def test_previa_mostra_anuncios_sem_criar_a_busca(painel):
    client, app = painel
    resp = _post(client, "/setup/busca", acao="previa", **_busca())
    assert resp.status_code == 200
    assert "iPhone 13 Pro x1" in resp.text and "199" in resp.text
    assert URL.replace("&", "&amp;") in resp.text
    assert _buscas(app) == []


def test_criar_a_primeira_busca_encerra_o_assistente(painel):
    client, app = painel
    resp = _post(client, "/setup/busca", acao="criar", **_busca())
    assert _destino(resp) == "/searches"
    (busca,) = _buscas(app)
    assert busca.name == "iPhone 13 Pro"
    assert busca.profile_key == "iphone"
    assert busca.teto_eur == 300
    assert busca.chat_id == ""
    assert busca.bloquear_vendedor_suspeito is True
    assert _lido(app, "setup_passo") == "fim"


@pytest.mark.parametrize(
    "mudanca",
    [
        {"profile_key": "", "url": "https://es.wallapop.com/search?keywords=bicicleta"},
        {"url": "https://exemplo.com/x"},
    ],
)
def test_busca_invalida_fica_no_passo(painel, mudanca):
    client, app = painel
    resp = _post(client, "/setup/busca", acao="criar", **_busca(**mudanca))
    assert resp.status_code == 200
    assert 'role="alert"' in resp.text
    assert _buscas(app) == []
    assert _lido(app, "setup_passo") == ""


# ------------------------------------------------------------- progress


@pytest.mark.parametrize(
    "passo, destino, gravado",
    [
        ("regiao", "/setup/ia", "ia"),
        ("ia", "/setup/telegram", "telegram"),
        ("telegram", "/setup/busca", "busca"),
        ("busca", "/searches", "fim"),
    ],
)
def test_pular_avanca_sem_gravar_nada_do_passo(painel, passo, destino, gravado):
    client, app = painel
    assert _destino(_post(client, "/setup/pular", passo=passo)) == destino
    assert _lido(app, "setup_passo") == gravado
    assert _lido(app, "idioma") == _lido(app, "telegram_token") == ""


def test_sair_do_assistente_encerra_de_vez(painel):
    client, app = painel
    assert _destino(_post(client, "/setup/sair")) == "/searches"
    assert _lido(app, "setup_passo") == "fim"
    assert _destino(client.get("/", follow_redirects=False)) == "/searches"


def test_setup_retoma_o_passo_onde_parou(painel):
    client, app = painel
    assert client.get("/setup", follow_redirects=False).headers["location"] == "/setup/regiao"
    _gravar(app, setup_passo="telegram")
    assert client.get("/setup", follow_redirects=False).headers["location"] == "/setup/telegram"


def test_voltar_a_um_passo_nao_regride_o_progresso(painel):
    client, app = painel
    _gravar(app, setup_passo="busca")
    _post(client, "/setup/regiao", idioma="es")
    assert _lido(app, "setup_passo") == "busca"


def test_refazer_depois_de_concluido_nao_faz_o_assistente_voltar(painel):
    client, app = painel
    _gravar(app, setup_passo="fim")
    assert client.get("/setup", follow_redirects=False).headers["location"] == "/setup/regiao"
    _post(client, "/setup/regiao", idioma="en")
    assert _lido(app, "setup_passo") == "fim"


def test_passo_desconhecido_da_404(painel):
    client, _app = painel
    assert client.get("/setup/nada", follow_redirects=False).status_code == 404


# ------------------------------------------------------------- entry points


def test_criar_a_conta_leva_ao_assistente(cfg):
    app = create_app(cfg, start_threads=False)
    with TestClient(app) as client:
        resp = client.post(
            "/setup/conta",
            data={
                "token": app.state.token_instalacao,
                "usuario": "dono",
                "senha": "senha-de-teste-123",
                "confirmacao": "senha-de-teste-123",
                "csrf_token": token_csrf(client, "/setup/conta"),
            },
            follow_redirects=False,
        )
        assert resp.headers["location"] == "/setup"
        assert client.get("/setup", follow_redirects=False).headers["location"] == "/setup/regiao"


def test_raiz_de_instancia_nova_abre_o_assistente(painel):
    client, _app = painel
    assert _destino(client.get("/", follow_redirects=False)) == "/setup"


def test_instancia_que_ja_tem_busca_nao_ve_o_assistente_sozinho(painel):
    client, app = painel
    with app.state.sf() as s:
        make_search(s, archived=True)
        s.commit()
    assert _destino(client.get("/", follow_redirects=False)) == "/searches"


def test_assistente_com_auth_off(cfg):
    app = create_app(replace(cfg, auth=False), start_threads=False)
    with TestClient(app) as client:
        assert client.get("/", follow_redirects=False).headers["location"] == "/setup"
        dados = {"idioma": "en", "csrf_token": token_csrf(client, "/setup/regiao")}
        resp = client.post("/setup/regiao", data=dados, follow_redirects=False)
    assert _destino(resp) == "/setup/ia"
    assert _lido(app, "idioma") == "en"


def test_tela_de_buscas_vazia_chama_o_assistente(painel):
    client, app = painel
    assert 'href="/setup"' in client.get("/searches").text
    with app.state.sf() as s:
        make_search(s)
        s.commit()
    assert 'href="/setup"' not in client.get("/searches").text


def test_linha_de_configuracao_incompleta(painel, monkeypatch):
    client, app = painel
    html = client.get("/searches").text
    assert "configuração incompleta" in html
    assert "falta IA e Telegram" in html and 'href="/setup/ia"' in html

    _gravar(app, gemini_api_key=CHAVE)
    html = client.get("/searches").text
    assert "falta Telegram" in html and 'href="/setup/telegram"' in html

    _gravar(app, telegram_token=TOKEN, telegram_chat_id="-10")
    assert 'class="incompleta"' not in client.get("/searches").text


def test_busca_com_grupo_proprio_conta_como_telegram_configurado(painel):
    client, app = painel
    _gravar(app, gemini_api_key=CHAVE, telegram_token=TOKEN)
    with app.state.sf() as s:
        make_search(s)
        s.commit()
    assert 'class="incompleta"' not in client.get("/searches").text


def test_chave_do_env_conta_como_ia_configurada(cfg):
    app = create_app(replace(cfg, auth=False, gemini_api_key=CHAVE), start_threads=False)
    with TestClient(app) as client:
        assert "falta Telegram" in client.get("/searches").text


def test_sistema_leva_de_volta_ao_assistente_e_edita_o_idioma(painel):
    client, app = painel
    assert 'href="/setup/regiao"' in client.get("/system").text
    resp = _post(client, "/system/idioma", idioma="en")
    assert _destino(resp) == "/system"
    assert _lido(app, "idioma") == "en"


@pytest.mark.parametrize("passo", PASSOS)
def test_formularios_do_assistente_levam_csrf(painel, passo):
    client, _app = painel
    html = client.get(f"/setup/{passo}").text
    formularios = re.findall(r'<form\b[^>]*method="post".*?</form>', html, re.S)
    assert formularios
    assert all('name="csrf_token"' in f for f in formularios)
    del client.headers["X-CSRF-Token"]
    assert _post(client, f"/setup/{passo}").status_code == 403


def test_previa_esconde_lixo_e_preco_zero_e_conta(painel):
    client, app = painel
    app.state.client_factory = lambda: FakeWallapopClient(
        pages=[
            [
                item("x1", price=199.0),
                item("x2", price=0.0, title="Funda iPhone 13 Pro"),
                item("x3", price=40.0, description="Vendo para piezas"),
                item("x4", price=5.0),
            ]
        ]
    )
    resp = _post(client, "/setup/busca", acao="previa", **_busca())
    assert "iPhone 13 Pro x1" in resp.text
    for escondido in ("Funda iPhone", "iPhone 13 Pro x3", "iPhone 13 Pro x4"):
        assert escondido not in resp.text
    assert "4 anúncios na primeira página" in resp.text or "4 anuncios" in resp.text.lower()
    assert "3" in re.search(
        r'class="hint">([^<]*prévia[^<]*|[^<]*vista previa[^<]*)<', resp.text
    ).group(1)
    assert _buscas(app) == []


@pytest.mark.parametrize(
    ("idioma", "texto"), [("en", "Products (general)"), ("es", "Productos (general)")]
)
def test_perfis_do_passo_da_busca_saem_no_idioma_do_painel(painel, idioma, texto):
    from app.settings_store import set_settings

    client, app = painel
    with app.state.sf() as s:
        set_settings(s, {"idioma": idioma})
    html = client.get("/setup/busca").text
    assert texto in html
    assert "Produtos (geral)" not in html


def test_rotulo_do_que_falta_sai_traduzido(sf, cfg):
    from app.assistente import faltando, no_idioma_do_dono
    from app.settings_store import set_settings

    with sf() as s:
        set_settings(s, {"idioma": "en"})
        with no_idioma_do_dono(s):
            assert [r for _passo, r in faltando(s, cfg)] == ["AI", "Telegram"]
