"""App FastAPI: dashboard e inicio das threads de trabalho no lifespan."""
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
from app.products import overrides


def create_app(cfg: Config | None = None,
               start_threads: bool | None = None) -> FastAPI:
    cfg = cfg or load_config()
    logging.basicConfig(level=cfg.log_level)
    # O httpx registra a URL completa em INFO. Isso inclui o token do Telegram
    # no caminho e, no Gemini, a chave na query string. Mantemos warnings e
    # erros, mas nunca o registro rotineiro de requisicao/resposta.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)
    engine = make_engine(cfg.db_path)
    run_migrations(engine, cfg.backup_dir)
    sf = make_session_factory(engine)
    # LIGACAO COM O REGISTRO EFETIVO (T1.21): perfis criados e overrides
    # gravados pelo painel so valem depois de `aplicar_efetivos`
    # (app/products/base.py), e `get_profile` e leitura pura de memoria, sem
    # I/O. Sem esta chamada aqui, um servidor recem-reiniciado responderia a
    # PRIMEIRA requisicao com o registro so-de-codigo, mesmo com overrides
    # gravados em ciclos anteriores; so alcancaria o estado certo quando o
    # worker rodasse o primeiro `loop_once` (ate 5s depois, e nunca em
    # `start_threads=False`, o caso dos testes).
    with sf() as s:
        overrides.talvez_recarregar(s)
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

            # mesma fila do painel: worker e previa do cadastro espacam JUNTOS
            client = WallapopClient(cfg, gate=app.state.gate)
            # o pool nasce com as chaves do painel, se houver: sem isto o bot
            # subiria batendo com a chave do .env ate a primeira mudanca
            pool = pool_efetivo(sf, cfg)
            # Onda 9: a IA tem laco proprio, e o worker fica so com o que fala
            # com o Wallapop (varreduras, vendedores) e com a manutencao.
            worker = Worker(sf, cfg, client, pool, stop_event=stop,
                            gate=app.state.gate, ia_separada=True)
            laco_ia = LacoIA(worker, stop_event=stop)
            sender = TelegramSender(sf, stop_event=stop)
            # `worker.pool` e nao `pool`: o worker recompoe o pool quando as
            # chaves mudam no painel, e o status do Telegram tem que falar da
            # cadeia em uso, nao da que subiu com o processo
            poller = CommandPoller(sf, quotas_fn=lambda: worker.pool.quotas_today(),
                                   stop_event=stop)
            # O remetente tambem: parado, o bot coleta e nao avisa ninguem. O
            # poller fica de fora (so responde /status).
            watchdog = Watchdog(worker, stop_event=stop,
                                outros=[laco_ia, sender])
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
    # A fila UNICA de requisicoes ao Wallapop deste processo. Nasce aqui, antes
    # das threads, porque o worker e as rotas do painel precisam da MESMA
    # instancia: duas filas espacando em paralelo nao sao um espacamento.
    app.state.gate = RequestGate(cfg.request_delay_min, cfg.request_delay_max)
    app.state.worker = None
    app.state.laco_ia = None
    # ponto de injecao para teste; em producao quem manda e `worker.pool`
    app.state.pool = None
    app.state.client_factory = None
    app.state.send_test_fn = None
    app.state.ia_pool_fn = None
    app.state.ia_test_last = 0.0  # ultimo teste de IA (cooldown do botao)

    from app.api.rotas_revisao import router as router_revisao
    from app.api.routes import router

    app.include_router(router)
    app.include_router(router_revisao)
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
