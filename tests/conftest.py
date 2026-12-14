import re

import pytest

from app.config import Config
from app.db import make_engine, make_session_factory
from app.models import Base


@pytest.fixture
def cfg(tmp_path) -> Config:
    return Config(
        db_path=str(tmp_path / "test.db"),
        backup_dir=str(tmp_path / "backups"),
        request_delay_min=0.0,
        request_delay_max=0.0,
    )


@pytest.fixture
def sf(cfg):
    engine = make_engine(cfg.db_path)
    Base.metadata.create_all(engine)
    factory = make_session_factory(engine)
    yield factory
    engine.dispose()


USUARIO = "dono"
SENHA = "senha-de-teste-123"


def token_csrf(client, url: str) -> str:
    """CSRF token of the current session, read from a page."""
    achado = re.search(r'name="csrf_token" value="([^"]+)"', client.get(url).text)
    assert achado, f"sem token CSRF em {url}"
    return achado.group(1)


def entrar(client, usuario: str = USUARIO, senha: str = SENHA):
    """POST the login form with a valid token; returns the response."""
    dados = {"usuario": usuario, "senha": senha, "csrf_token": token_csrf(client, "/login")}
    return client.post("/login", data=dados, follow_redirects=False)


@pytest.fixture
def web(cfg):
    """Panel client already logged in, sending the CSRF token on every request."""
    from fastapi.testclient import TestClient

    from app import auth
    from app.api.main import create_app

    app = create_app(cfg=cfg, start_threads=False)
    with app.state.sf() as s:
        auth.criar_dono(s, USUARIO, SENHA)
    with TestClient(app) as client:
        assert entrar(client).status_code == 303
        client.headers["X-CSRF-Token"] = token_csrf(client, "/system")
        app.state.menu_cache = None  # logging in rendered the menu
        yield client, app
