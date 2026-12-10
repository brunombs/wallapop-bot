import httpx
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


@pytest.fixture
def web(cfg):
    from fastapi.testclient import TestClient

    from app.api.main import create_app

    app = create_app(cfg=cfg, start_threads=False)
    with TestClient(app) as client:
        yield client, app


@pytest.fixture(autouse=True)
def _sem_rede_nas_fotos(monkeypatch):
    """No test reaches the network: the photo client answers 404."""
    monkeypatch.setattr(
        "app.fotos.cliente_padrao",
        lambda: httpx.Client(transport=httpx.MockTransport(lambda req: httpx.Response(404))),
    )
