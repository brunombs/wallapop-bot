"""FastAPI app: the panel, plus the worker threads started in the lifespan."""

from __future__ import annotations

import logging
import os
import threading
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import Depends, FastAPI
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from app import auth
from app.api import seguranca
from app.api.idioma import Idioma
from app.config import Config, load_config
from app.db import make_engine, make_session_factory
from app.limites import RequestGate
from app.migrate import run_migrations


def _criar_threads(app: FastAPI, stop: threading.Event) -> list[threading.Thread]:
    """Build the five background threads, without starting them."""
    from app.ai.providers import pool_efetivo
    from app.config_dinamica import cfg_do_cliente
    from app.telegram import CommandPoller, TelegramSender
    from app.wallapop.client import WallapopClient
    from app.worker import LacoIA, Watchdog, Worker

    cfg, sf = app.state.cfg, app.state.sf
    # Shares the panel gate so all Wallapop requests are spaced together.
    client = WallapopClient(cfg_do_cliente(sf, cfg), gate=app.state.gate)
    # Start with the keys saved in the panel, not only the .env ones.
    pool = pool_efetivo(sf, cfg)
    worker = Worker(sf, cfg, client, pool, stop_event=stop, gate=app.state.gate, ia_separada=True)
    laco_ia = LacoIA(worker, stop_event=stop)
    sender = TelegramSender(sf, stop_event=stop)
    # `worker.pool`, not `pool`: the worker rebuilds it when keys change.
    poller = CommandPoller(sf, quotas_fn=lambda: worker.pool.quotas_today(), stop_event=stop)
    # The poller is left out: it only answers /status.
    watchdog = Watchdog(worker, stop_event=stop, outros=[laco_ia, sender])
    app.state.worker = worker
    app.state.laco_ia = laco_ia
    return [worker, laco_ia, sender, poller, watchdog]


def _iniciar_estado(app: FastAPI, cfg: Config, sf) -> None:
    app.state.cfg = cfg
    app.state.sf = sf
    # Single Wallapop request queue for the process. The worker and the panel
    # routes must share this instance, or requests are not really spaced.
    app.state.gate = RequestGate(cfg.request_delay_min, cfg.request_delay_max)
    app.state.worker = None
    app.state.laco_ia = None
    # Test hook; in production `worker.pool` is used.
    app.state.pool = None
    app.state.client_factory = None
    app.state.send_test_fn = None
    app.state.telegram_http = None
    app.state.ia_pool_fn = None
    app.state.ia_test_last = float("-inf")  # cooldown for the AI test button
    app.state.tentativas = auth.Tentativas()
    app.state.token_instalacao = auth.token_de_instalacao(sf) if cfg.auth else None


def _montar_telas(app: FastAPI) -> None:
    from app.api import (
        rotas_acesso,
        rotas_anuncios,
        rotas_arquivo,
        rotas_assistente,
        rotas_cadastro,
        rotas_local,
        rotas_revisao,
        rotas_sistema,
        rotas_status,
        rotas_topicos,
        routes,
    )

    telas_de_revisao = (rotas_revisao,) if app.state.cfg.revisao else ()
    for tela in (
        routes,
        rotas_cadastro,
        rotas_local,
        rotas_topicos,
        rotas_arquivo,
        rotas_anuncios,
        rotas_status,
        rotas_sistema,
        *telas_de_revisao,
        rotas_acesso,
        # After `rotas_acesso`: its `/setup/{passo}` would shadow `/setup/conta`.
        rotas_assistente,
    ):
        app.include_router(tela.router)
    static_dir = Path(__file__).parent / "static"
    app.mount("/static", StaticFiles(directory=str(static_dir)), name="static")

    @app.get("/favicon.ico", include_in_schema=False)
    def favicon():
        return FileResponse(static_dir / "favicon.svg", media_type="image/svg+xml")


class _IgnorarHealth(logging.Filter):
    """Drop routine 200 /health polls from uvicorn access logs."""

    def filter(self, record: logging.LogRecord) -> bool:
        msg = record.getMessage()
        return not ('"GET /health ' in msg and " 200" in msg)


def create_app(cfg: Config | None = None, start_threads: bool | None = None) -> FastAPI:
    cfg = cfg or load_config()
    logging.basicConfig(level=cfg.log_level)
    # httpx logs full URLs at INFO, which include the Telegram token and the
    # Gemini API key.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)
    acesso = logging.getLogger("uvicorn.access")
    if not any(isinstance(f, _IgnorarHealth) for f in acesso.filters):
        acesso.addFilter(_IgnorarHealth())
    engine = make_engine(cfg.db_path)
    run_migrations(engine, cfg.backup_dir)
    sf = make_session_factory(engine)
    if start_threads is None:
        start_threads = os.environ.get("RUN_WORKER", "1") != "0"

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        stop = threading.Event()
        threads = _criar_threads(app, stop) if start_threads else []
        for thread in threads:
            thread.start()
        yield
        stop.set()
        for thread in threads:
            thread.join(timeout=10)
            fechar = getattr(thread, "fechar", None)
            if callable(fechar):
                fechar()

    # The generated API docs are plain routes, which `exigir_dono` would not cover.
    app = FastAPI(
        title="Wallapop Bot",
        lifespan=lifespan,
        dependencies=[Depends(auth.exigir_dono)],
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )
    _iniciar_estado(app, cfg, sf)
    seguranca.instalar(app, auth.chave_de_sessao(cfg))
    # Outermost, so the security refusals are translated too.
    app.add_middleware(Idioma)
    _montar_telas(app)
    return app


_app: FastAPI | None = None


def __getattr__(name: str):
    if name == "app":
        global _app
        if _app is None:
            _app = create_app()
        return _app
    raise AttributeError(name)
