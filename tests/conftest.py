import os
import re
import shutil
from pathlib import Path

import pytest

from app import auth, i18n
from app.config import Config
from app.db import make_engine, make_session_factory
from app.migrate import run_migrations
from app.models import Base


@pytest.fixture(scope="session", autouse=True)
def catalogos():
    """The `.mo` files are not in git; the image builds them, tests do the same."""
    from babel.messages.mofile import write_mo
    from babel.messages.pofile import read_po

    for po in (Path(__file__).parent.parent / "app" / "locale").glob("*/LC_MESSAGES/*.po"):
        with po.open("rb") as entrada:
            catalogo = read_po(entrada, locale=po.parts[-3])
        # Atomic swap: under xdist another worker may be reading the same file.
        temporario = po.with_suffix(f".{os.getpid()}.tmp")
        with temporario.open("wb") as saida:
            write_mo(saida, catalogo)
        temporario.replace(po.with_suffix(".mo"))


@pytest.fixture(autouse=True)
def idioma_do_texto_fonte(monkeypatch):
    """Tests assert the source texts; `test_i18n` switches back to Spanish."""
    monkeypatch.setattr(i18n, "PADRAO", "pt-BR")


@pytest.fixture
def cfg(tmp_path) -> Config:
    return Config(
        db_path=str(tmp_path / "test.db"),
        backup_dir=str(tmp_path / "backups"),
        request_delay_min=0.0,
        request_delay_max=0.0,
        revisao=True,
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


@pytest.fixture(scope="session")
def banco_migrado(tmp_path_factory) -> Path:
    """An empty database at head: running every migration per test is slow."""
    caminho = tmp_path_factory.mktemp("modelo") / "migrado.db"
    engine = make_engine(str(caminho))
    run_migrations(engine)
    # Closing the last connection folds the -wal file into the database.
    engine.dispose()
    return caminho


@pytest.fixture
def web(cfg, banco_migrado, monkeypatch):
    """Panel client already logged in, sending the CSRF token on every request."""
    from fastapi.testclient import TestClient

    from app.api.main import create_app

    shutil.copyfile(banco_migrado, cfg.db_path)
    # The cost is stored in each hash, so a cheap one still goes through scrypt.
    monkeypatch.setattr(auth, "_N", 2**4)
    app = create_app(cfg=cfg, start_threads=False)
    with app.state.sf() as s:
        auth.criar_dono(s, USUARIO, SENHA)
    with TestClient(app) as client:
        assert entrar(client).status_code == 303
        client.headers["X-CSRF-Token"] = token_csrf(client, "/system")
        app.state.menu_cache = None  # logging in rendered the menu
        yield client, app
