import httpx
import pytest

from app.config import Config
from app.db import init_db, make_engine, make_session_factory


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
    init_db(engine)
    factory = make_session_factory(engine)
    yield factory
    engine.dispose()


@pytest.fixture
def web(cfg):
    from fastapi.testclient import TestClient

    from app.api.main import create_app

    app = create_app(cfg=cfg, start_threads=False)
    with TestClient(app) as client:
        yield client, app


@pytest.fixture(autouse=True)
def _perfis_efetivos_isolados():
    """`_EFETIVO` (app.products.base) e o cache de `app.products.overrides`
    sao globais de PROCESSO (mesmo desenho da OLX: um registro por processo,
    nao por banco). Sem este reset, um teste que cria ou sobrescreve um
    perfil pelo painel vazaria o resultado para o proximo teste, que roda com
    um banco totalmente diferente e nunca gravou aquele perfil.
    """
    from app.products import overrides
    from app.products.base import aplicar_efetivos

    yield
    aplicar_efetivos({})
    overrides.limpar_cache()


@pytest.fixture(autouse=True)
def _sem_rede_nas_fotos(monkeypatch):
    """Nenhum teste sai para a rede: o cliente das fotos responde 404."""
    monkeypatch.setattr(
        "app.fotos.cliente_padrao",
        lambda: httpx.Client(transport=httpx.MockTransport(
            lambda req: httpx.Response(404))))
