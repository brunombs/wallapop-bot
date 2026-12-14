"""Middleware that renders each request in the language chosen in the panel."""

from __future__ import annotations

import logging

from app import i18n
from app.assistente import CHAVE_IDIOMA
from app.settings_store import get_setting

log = logging.getLogger(__name__)


class Idioma:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and not scope["path"].startswith("/static/"):
            # Read on every request, so a change applies to the next page.
            i18n.definir(_escolhido(scope["app"]))
        await self.app(scope, receive, send)


def _escolhido(app) -> str:
    try:
        with app.state.sf() as s:
            return get_setting(s, CHAVE_IDIOMA) or i18n.PADRAO
    except Exception:
        log.exception("painel: nao consegui ler o idioma")
        return i18n.PADRAO
