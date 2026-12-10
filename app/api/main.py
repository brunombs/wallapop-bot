"""FastAPI app: the panel, plus the worker threads started in the lifespan."""

from __future__ import annotations

import logging
import os
import threading
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

from app.config import Config, load_config
from app.db import make_engine, make_session_factory
from app.limites import RequestGate
from app.migrate import run_migrations


def create_app(cfg: Config | None = None, start_threads: bool | None = None) -> FastAPI:
    cfg = cfg or load_config()
    logging.basicConfig(level=cfg.log_level)
    # httpx logs full URLs at INFO, which include the Telegram token and the
    # Gemini API key.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)
    engine = make_engine(cfg.db_path)
    run_migrations(engine, cfg.backup_dir)
    sf = make_session_factory(engine)
    if start_threads is None:
        start_threads = os.environ.get("RUN_WORKER", "1") != "0"

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        threads = []
        stop = threading.Event()
        if start_threads:
            from app.ai.providers import pool_efetivo
            from app.telegram import CommandPoller, TelegramSender
            from app.wallapop.client import WallapopClient
            from app.worker import LacoIA, Watchdog, Worker

            # Shares the panel gate so all Wallapop requests are spaced together.
            client = WallapopClient(cfg, gate=app.state.gate)
            # Start with the keys saved in the panel, not only the .env ones.
            pool = pool_efetivo(sf, cfg)
            worker = Worker(
                sf, cfg, client, pool, stop_event=stop, gate=app.state.gate, ia_separada=True
            )
            laco_ia = LacoIA(worker, stop_event=stop)
            sender = TelegramSender(sf, stop_event=stop)
            # `worker.pool`, not `pool`: the worker rebuilds it when keys change.
            poller = CommandPoller(
                sf, quotas_fn=lambda: worker.pool.quotas_today(), stop_event=stop
            )
            # The poller is left out: it only answers /status.
            watchdog = Watchdog(worker, stop_event=stop, outros=[laco_ia, sender])
            app.state.worker = worker
            app.state.laco_ia = laco_ia
            threads = [worker, laco_ia, sender, poller, watchdog]
            for thread in threads:
                thread.start()
        yield
        stop.set()
        for thread in threads:
            thread.join(timeout=10)

    app = FastAPI(title="Wallapop Bot", lifespan=lifespan)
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
    app.state.ia_pool_fn = None
    app.state.ia_test_last = 0.0  # cooldown for the AI test button

    from app.api import rotas_anuncios, rotas_revisao, rotas_sistema, rotas_status, routes

    for tela in (routes, rotas_anuncios, rotas_status, rotas_sistema, rotas_revisao):
        app.include_router(tela.router)
    static_dir = Path(__file__).parent / "static"
    app.mount("/static", StaticFiles(directory=str(static_dir)), name="static")
    return app


_app: FastAPI | None = None


def __getattr__(name: str):
    if name == "app":
        global _app
        if _app is None:
            _app = create_app()
        return _app
    raise AttributeError(name)
