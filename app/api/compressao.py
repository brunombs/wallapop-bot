"""Middleware that gzips the text responses of the panel."""

from __future__ import annotations

from starlette.datastructures import Headers
from starlette.middleware.gzip import GZipMiddleware


class Compressao:
    def __init__(self, app):
        self.app = app
        self.gzip = GZipMiddleware(app, minimum_size=1000, compresslevel=5)

    async def __call__(self, scope, receive, send):
        alvo = self.gzip
        # Chosen by path: the content type is only known inside Starlette's responder.
        # Photos are already compressed, and gzip over a 206 corrupts the ranges.
        if scope["type"] == "http" and (
            scope["path"].endswith("/foto") or "range" in Headers(scope=scope)
        ):
            alvo = self.app
        await alvo(scope, receive, send)
