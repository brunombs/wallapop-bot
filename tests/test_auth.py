"""Owner account: installation token, login, session and rate limit."""

import logging
import stat
from dataclasses import replace
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import auth, cli
from app.api.main import create_app
from app.models import Owner
from tests.conftest import SENHA, USUARIO, entrar, token_csrf

PROTEGIDAS = ["/", "/searches", "/listings", "/system", "/enviados", "/revisao/export.json"]


@pytest.fixture
def novo(cfg):
    """Panel with no account yet, anonymous client."""
    app = create_app(cfg, start_threads=False)
    with TestClient(app) as client:
        yield client, app


@pytest.fixture
def anonimo(cfg):
    """Panel with an account, anonymous client."""
    app = create_app(cfg, start_threads=False)
    with app.state.sf() as s:
        auth.criar_dono(s, USUARIO, SENHA)
    with TestClient(app) as client:
        yield client, app


def _criar_conta(client, token, usuario=USUARIO, senha=SENHA, confirmacao=None):
    return client.post(
        "/setup/conta",
        data={
            "token": token,
            "usuario": usuario,
            "senha": senha,
            "confirmacao": senha if confirmacao is None else confirmacao,
            "csrf_token": token_csrf(client, "/setup/conta"),
        },
        follow_redirects=False,
    )


@pytest.mark.parametrize("rota", PROTEGIDAS)
def test_rota_protegida_sem_sessao_vai_para_o_login(anonimo, rota):
    client, _app = anonimo
    resp = client.get(rota, follow_redirects=False)
    assert resp.status_code == 303
    assert resp.headers["location"] == "/login"


@pytest.mark.parametrize("rota", [*PROTEGIDAS, "/login"])
def test_sem_conta_tudo_leva_ao_primeiro_acesso(novo, rota):
    client, _app = novo
    resp = client.get(rota, follow_redirects=False)
    assert resp.status_code == 303
    assert resp.headers["location"] == "/setup/conta"


def test_pedido_do_js_sem_sessao_recebe_401(anonimo):
    client, _app = anonimo
    resp = client.get("/system/secao/banco?fragmento=1", follow_redirects=False)
    assert resp.status_code == 401
    resp = client.get("/listings", headers={"Accept": "application/json"}, follow_redirects=False)
    assert resp.status_code == 401
    assert resp.json()["ok"] is False


def test_host_forjado_nao_passa_por_rota_livre(anonimo):
    """`request.url` is built from the Host header, and `exigir_dono` reads its path."""
    client, _app = anonimo
    r = client.get("/system", headers={"host": "x/login?"}, follow_redirects=False)
    assert r.status_code == 303
    assert r.headers["location"] == "/login"


def test_documentacao_automatica_da_api_fica_desligada(anonimo):
    client, _app = anonimo
    for rota in ("/docs", "/redoc", "/openapi.json"):
        assert client.get(rota, follow_redirects=False).status_code == 404


def test_static_e_health_abrem_sem_sessao(anonimo):
    client, _app = anonimo
    assert client.get("/static/style.css").status_code == 200
    assert client.get("/health").json() == {"ok": False}


def test_health_com_sessao_mostra_detalhes(web):
    client, _app = web
    assert "worker_alive" in client.get("/health").json()


def test_telas_de_acesso_nao_mostram_o_menu(anonimo):
    client, _app = anonimo
    pagina = client.get("/login").text
    assert 'aria-label="Principal"' not in pagina
    assert "Sistema" not in pagina


def test_login_certo_abre_o_painel(anonimo):
    client, _app = anonimo
    resp = entrar(client)
    assert resp.status_code == 303
    assert resp.headers["location"] == "/searches"
    assert client.get("/system").status_code == 200


@pytest.mark.parametrize("usuario, senha", [(USUARIO, "errada"), ("outro", SENHA)])
def test_login_errado_da_mensagem_generica(anonimo, usuario, senha):
    client, _app = anonimo
    resp = entrar(client, usuario, senha)
    assert resp.status_code == 401
    assert "Usuário ou senha inválidos" in resp.text
    assert client.get("/system", follow_redirects=False).status_code == 303


def test_cookie_de_sessao_e_httponly_lax_e_secure_so_com_https(cfg):
    app = create_app(cfg, start_threads=False)
    with app.state.sf() as s:
        auth.criar_dono(s, USUARIO, SENHA)
    for base, seguro in (("http://testserver", False), ("https://testserver", True)):
        with TestClient(app, base_url=base) as client:
            cookie = entrar(client).headers["set-cookie"].lower()
        assert "httponly" in cookie
        assert "samesite=lax" in cookie
        assert "max-age=2592000" in cookie
        assert ("secure" in cookie) is seguro


def test_login_por_http_fora_de_localhost_avisa(anonimo, cfg):
    client, app = anonimo
    assert "sem HTTPS" in client.get("/login").text
    with TestClient(app, base_url="http://localhost:8000") as local:
        assert "sem HTTPS" not in local.get("/login").text


def test_sair_encerra_a_sessao(web):
    client, _app = web
    resp = client.post("/logout", follow_redirects=False)
    assert resp.headers["location"] == "/login"
    assert client.get("/system", follow_redirects=False).status_code == 303


def test_sessao_vence_em_30_dias(web, monkeypatch):
    client, _app = web
    depois = auth.agora() + 31 * 24 * 3600
    monkeypatch.setattr(auth, "agora", lambda: depois)
    assert client.get("/system", follow_redirects=False).status_code == 303


def test_forca_bruta_trava_o_ip_apos_5_erros(anonimo):
    client, _app = anonimo
    for _ in range(5):
        assert entrar(client, senha="errada").status_code == 401
    resp = entrar(client)  # even the right password waits
    assert resp.status_code == 429
    assert "Muitas tentativas" in resp.text


def test_trava_expira_depois_de_15_minutos(anonimo, monkeypatch):
    client, app = anonimo
    relogio = [1000.0]
    app.state.tentativas = auth.Tentativas(relogio=lambda: relogio[0])
    for _ in range(5):
        entrar(client, senha="errada")
    relogio[0] += 15 * 60 + 1
    assert entrar(client).status_code == 303


def test_acertar_zera_a_contagem(anonimo):
    client, _app = anonimo
    for _ in range(4):
        entrar(client, senha="errada")
    assert entrar(client).status_code == 303
    client.cookies.clear()
    assert entrar(client, senha="errada").status_code == 401


def test_x_forwarded_for_falso_nao_dribla_limite_de_tentativas(anonimo):
    client, _app = anonimo
    token = token_csrf(client, "/login")
    for i in range(5):
        resp = client.post(
            "/login",
            data={"usuario": USUARIO, "senha": "errada", "csrf_token": token},
            headers={"X-Forwarded-For": f"203.0.113.{i + 1}"},
            follow_redirects=False,
        )
        assert resp.status_code == 401
    bloqueado = client.post(
        "/login",
        data={"usuario": USUARIO, "senha": SENHA, "csrf_token": token},
        headers={"X-Forwarded-For": "203.0.113.99"},
        follow_redirects=False,
    )
    assert bloqueado.status_code == 429


def test_token_de_instalacao_sai_no_log_so_sem_conta(cfg, caplog):
    with caplog.at_level(logging.WARNING):
        app = create_app(cfg, start_threads=False)
    token = app.state.token_instalacao
    assert token and f"INSTALL TOKEN: {token}" in caplog.text

    with app.state.sf() as s:
        auth.criar_dono(s, USUARIO, SENHA)
    caplog.clear()
    with caplog.at_level(logging.WARNING):
        outro = create_app(cfg, start_threads=False)
    assert outro.state.token_instalacao is None
    assert "instala" not in caplog.text.lower()


def test_criar_conta_exige_o_token(novo):
    client, app = novo
    resp = _criar_conta(client, "chute")
    assert resp.status_code == 403
    with app.state.sf() as s:
        assert s.get(Owner, 1) is None


def test_chutar_o_token_tambem_trava(novo):
    client, app = novo
    for _ in range(5):
        _criar_conta(client, "chute")
    assert _criar_conta(client, app.state.token_instalacao).status_code == 429


def test_criar_conta_entra_e_apaga_o_token(novo):
    client, app = novo
    resp = _criar_conta(client, app.state.token_instalacao)
    assert resp.status_code == 303
    assert app.state.token_instalacao is None
    assert client.get("/system").status_code == 200
    with app.state.sf() as s:
        dono = s.get(Owner, 1)
        assert dono.usuario == USUARIO
        assert dono.senha_hash.startswith("scrypt$")
        assert SENHA not in dono.senha_hash
    assert client.get("/setup/conta", follow_redirects=False).headers["location"] == "/login"


@pytest.mark.parametrize(
    "usuario, senha, confirmacao",
    [("", SENHA, SENHA), (USUARIO, "curta", "curta"), (USUARIO, SENHA, "diferente-123")],
)
def test_criar_conta_valida_os_campos(novo, usuario, senha, confirmacao):
    client, app = novo
    resp = _criar_conta(client, app.state.token_instalacao, usuario, senha, confirmacao)
    assert resp.status_code == 400
    with app.state.sf() as s:
        assert s.get(Owner, 1) is None


def test_hash_tem_sal_proprio():
    a, b = auth.gerar_hash(SENHA), auth.gerar_hash(SENHA)
    assert a != b
    assert auth.senha_confere(SENHA, a)
    assert not auth.senha_confere("outra", a)


def test_secret_key_e_gerada_uma_vez_com_permissao_600(cfg):
    caminho = Path(cfg.db_path).parent / "secret_key"
    primeira = auth.chave_de_sessao(cfg)
    assert stat.S_IMODE(caminho.stat().st_mode) == 0o600
    assert auth.chave_de_sessao(cfg) == primeira
    assert auth.chave_de_sessao(replace(cfg, secret_key="do-ambiente")) == "do-ambiente"


def test_sessao_sobrevive_ao_reinicio(cfg, web):
    client, _app = web
    with TestClient(create_app(cfg, start_threads=False)) as outro:
        outro.cookies.update(client.cookies)
        assert outro.get("/system", follow_redirects=False).status_code == 200


def test_trocar_a_senha_invalida_a_sessao(web):
    client, app = web
    with app.state.sf() as s:
        auth.trocar_senha(s, "outra-senha-456")
    assert client.get("/system", follow_redirects=False).status_code == 303
    client.cookies.clear()
    del client.headers["X-CSRF-Token"]
    assert entrar(client, senha="outra-senha-456").status_code == 303


def test_cli_redefine_a_senha(web, cfg, monkeypatch):
    client, app = web
    monkeypatch.setattr(cli, "load_config", lambda: cfg)
    monkeypatch.setattr("getpass.getpass", lambda *_: "nova-senha-789")
    assert cli.main(["redefinir-senha"]) == 0
    assert client.get("/system", follow_redirects=False).status_code == 303
    with app.state.sf() as s:
        assert auth.senha_confere("nova-senha-789", s.get(Owner, 1).senha_hash)


@pytest.mark.parametrize("senhas", [["curta", "curta"], ["nova-senha-789", "outra-coisa-789"]])
def test_cli_recusa_senha_ruim(web, cfg, monkeypatch, senhas):
    _client, app = web
    respostas = iter(senhas)
    monkeypatch.setattr(cli, "load_config", lambda: cfg)
    monkeypatch.setattr("getpass.getpass", lambda *_: next(respostas))
    assert cli.main(["redefinir-senha"]) == 1
    with app.state.sf() as s:
        assert auth.senha_confere(SENHA, s.get(Owner, 1).senha_hash)


def test_cli_sem_conta_nao_cria(cfg, monkeypatch, capsys):
    create_app(cfg, start_threads=False)
    monkeypatch.setattr(cli, "load_config", lambda: cfg)
    assert cli.main(["redefinir-senha"]) == 1
    assert "/setup/conta" in capsys.readouterr().out


def test_auth_off_abre_sem_login_com_faixa(cfg):
    app = create_app(replace(cfg, auth=False), start_threads=False)
    assert app.state.token_instalacao is None
    with TestClient(app) as client:
        pagina = client.get("/system", follow_redirects=False)
        assert pagina.status_code == 200
        assert "sem login: use só atrás de VPN ou em localhost" in pagina.text
        assert "Sair" not in pagina.text
        assert "worker_alive" in client.get("/health").json()
        for rota in ("/login", "/setup/conta"):
            assert client.get(rota, follow_redirects=False).headers["location"] == "/searches"


def test_com_login_nao_ha_faixa(web):
    client, _app = web
    pagina = client.get("/system").text
    assert "sem login:" not in pagina
    assert "Sair" in pagina


@pytest.mark.parametrize(
    "valor, ligado", [("", True), ("on", True), ("off", False), (" OFF ", False), ("x", True)]
)
def test_variavel_auth_so_desliga_com_off(monkeypatch, valor, ligado):
    from app.config import load_config

    monkeypatch.setenv("AUTH", valor)
    assert load_config().auth is ligado
