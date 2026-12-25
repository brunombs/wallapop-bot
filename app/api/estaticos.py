"""Static files with a content hash in the URL, so browsers can keep them."""

from __future__ import annotations

import hashlib
import os
from functools import lru_cache
from pathlib import Path

from fastapi.staticfiles import StaticFiles
from starlette.datastructures import QueryParams

PASTA = Path(__file__).parent / "static"


@lru_cache(maxsize=32)
def _resumo(caminho: str, mtime_ns: int, tamanho: int) -> str:
    # Date and size are only the cache key, so an edited file is hashed again.
    return hashlib.sha256(Path(caminho).read_bytes()).hexdigest()[:10]


def _versao(caminho, st: os.stat_result) -> str:
    return _resumo(str(caminho), st.st_mtime_ns, st.st_size)


def url_estatica(nome: str) -> str:
    caminho = PASTA / nome
    return f"/static/{nome}?v={_versao(caminho, caminho.stat())}"


class Estaticos(StaticFiles):
    def file_response(self, full_path, stat_result, scope, status_code=200):
        resposta = super().file_response(full_path, stat_result, scope, status_code)
        pedida = QueryParams(scope["query_string"]).get("v")
        # Only the current hash may be kept. `private` because these responses
        # carry the session cookie.
        resposta.headers["Cache-Control"] = (
            "private, max-age=31536000, immutable"
            if pedida == _versao(full_path, stat_result)
            else "no-cache"
        )
        return resposta
