"""The single owner account: password hash, session and login rate limit."""

from __future__ import annotations

import hashlib
import hmac
import logging
import os
import secrets
import threading
import time
from pathlib import Path

from fastapi import HTTPException, Request
from sqlalchemy.orm import Session

from app.config import Config
from app.db import utcnow
from app.models import Owner

log = logging.getLogger(__name__)

SESSAO_S = 30 * 24 * 3600
SENHA_MINIMA = 8

# Routes reachable without a session. `/static` is a mount, outside dependencies.
LIVRES = {"/login", "/setup/conta", "/health", "/favicon.ico"}

# Stored inside each hash, so they can be raised without breaking old ones.
_N, _R, _P = 2**14, 8, 1


def agora() -> float:
    return time.time()


def _scrypt(senha: str, sal: bytes, n: int, r: int, p: int) -> bytes:
    return hashlib.scrypt(senha.encode(), salt=sal, n=n, r=r, p=p, dklen=32)


def gerar_hash(senha: str) -> str:
    sal = secrets.token_bytes(16)
    return f"scrypt${_N}${_R}${_P}${sal.hex()}${_scrypt(senha, sal, _N, _R, _P).hex()}"


def senha_confere(senha: str, guardado: str) -> bool:
    _nome, n, r, p, sal, esperado = guardado.split("$")
    obtido = _scrypt(senha, bytes.fromhex(sal), int(n), int(r), int(p))
    return hmac.compare_digest(obtido, bytes.fromhex(esperado))


# Checked when the user name is wrong, so both cases take the same time.
_HASH_FALSO = gerar_hash(secrets.token_urlsafe(16))


def dono(session: Session) -> Owner | None:
    return session.get(Owner, 1)


def criar_dono(session: Session, usuario: str, senha: str) -> Owner:
    """Create the account and commit; the fixed id rejects a second one."""
    linha = Owner(id=1, usuario=usuario, senha_hash=gerar_hash(senha))
    session.add(linha)
    session.commit()
    return linha


def trocar_senha(session: Session, senha: str) -> None:
    linha = dono(session)
    linha.senha_hash = gerar_hash(senha)
    linha.senha_trocada_em = utcnow()
    session.commit()


def autenticar(session: Session, usuario: str, senha: str) -> Owner | None:
    linha = dono(session)
    certo = linha is not None and hmac.compare_digest(usuario.encode(), linha.usuario.encode())
    confere = senha_confere(senha, linha.senha_hash if certo else _HASH_FALSO)
    return linha if certo and confere else None


def _versao(linha: Owner) -> str:
    """Changes with every password, which ends the older sessions."""
    return hashlib.sha256(linha.senha_hash.encode()).hexdigest()[:16]


def abrir_sessao(request: Request, linha: Owner) -> None:
    request.session.clear()
    request.session.update(dono=_versao(linha), desde=agora())


def esta_logado(request: Request) -> bool:
    versao = request.session.get("dono")
    if not versao or agora() - request.session.get("desde", 0) > SESSAO_S:
        return False
    with request.app.state.sf() as s:
        linha = dono(s)
        return linha is not None and versao == _versao(linha)


class SessaoExpirada(Exception):
    """A request made by the panel's JS, which needs a 401 it can show."""


def exigir_dono(request: Request) -> None:
    """App-wide dependency: without a session, only `LIVRES` answers."""
    if not request.app.state.cfg.auth or request.url.path in LIVRES:
        return
    if esta_logado(request):
        return
    # A fetch would follow a redirect and read the login page as its result.
    if "application/json" in request.headers.get("accept", "") or (
        "fragmento" in request.query_params
    ):
        raise SessaoExpirada
    with request.app.state.sf() as s:
        destino = "/login" if dono(s) else "/setup/conta"
    raise HTTPException(303, headers={"Location": destino})


class Tentativas:
    """In-memory limit of failed attempts per IP."""

    MAXIMO = 5
    JANELA_S = 15 * 60

    def __init__(self, relogio=time.monotonic):
        self._relogio = relogio
        self._falhas: dict[str, list[float]] = {}
        self._trava = threading.Lock()

    def reservar(self, ip: str) -> bool:
        """Count an attempt before checking it, so parallel requests cannot
        slip past the limit. False when the IP has to wait."""
        with self._trava:
            corte = self._relogio() - self.JANELA_S
            self._falhas = {
                k: vivas for k, v in self._falhas.items() if (vivas := [t for t in v if t > corte])
            }
            falhas = self._falhas.setdefault(ip, [])
            if len(falhas) >= self.MAXIMO:
                return False
            falhas.append(self._relogio())
            return True

    def limpar(self, ip: str) -> None:
        with self._trava:
            self._falhas.pop(ip, None)


def chave_de_sessao(cfg: Config) -> str:
    """`SECRET_KEY` from the environment, else a key kept beside the database."""
    if cfg.secret_key:
        return cfg.secret_key
    caminho = Path(cfg.db_path).parent / "secret_key"
    if caminho.exists() and (chave := caminho.read_text().strip()):
        return chave
    chave = secrets.token_urlsafe(48)
    caminho.parent.mkdir(parents=True, exist_ok=True)
    descritor = os.open(caminho, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(descritor, "w") as arquivo:
        os.fchmod(arquivo.fileno(), 0o600)
        arquivo.write(chave)
    return chave


def token_de_instalacao(sf) -> str | None:
    """Token needed to create the account, so a stranger cannot claim an
    exposed instance. Printed to the log; None once there is an account."""
    with sf() as s:
        if dono(s) is not None:
            return None
    token = secrets.token_urlsafe(16)
    log.warning("First access: create the account in the panel. INSTALL TOKEN: %s", token)
    return token
