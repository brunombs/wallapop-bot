"""Setup wizard state: progress, language and what is still unconfigured."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager

from sqlalchemy import select
from sqlalchemy.orm import Session

from app import i18n
from app.config import Config
from app.config_dinamica import config_efetiva
from app.models import Search
from app.settings_store import get_setting, set_setting

PASSOS = ("regiao", "ia", "telegram", "busca")
FIM = "fim"
CHAVE_PASSO = "setup_passo"
CHAVE_IDIOMA = "idioma"
IDIOMAS = {"es": "Español", "pt-BR": "Português (Brasil)", "en": "English"}


def idioma(session: Session) -> str:
    return get_setting(session, CHAVE_IDIOMA) or i18n.PADRAO


@contextmanager
def no_idioma_do_dono(session: Session) -> Iterator[None]:
    """Translate in the chosen language: for text written by the bot's threads.

    The language lives in a context variable, so each thread sees only its own.
    """
    with i18n.usando(idioma(session)):
        yield


def passo_atual(session: Session) -> str:
    """Where to resume. A finished wizard reopens from the start."""
    guardado = get_setting(session, CHAVE_PASSO)
    return guardado if guardado in PASSOS else PASSOS[0]


def avancar(session: Session, passo: str) -> str | None:
    """Record that `passo` is done and commit; returns the next step, if any.

    Revisiting an earlier step never moves the saved progress back.
    """
    indice = PASSOS.index(passo) + 1
    seguinte = PASSOS[indice] if indice < len(PASSOS) else None
    guardado = get_setting(session, CHAVE_PASSO)
    if guardado != FIM and (seguinte is None or indice > PASSOS.index(passo_atual(session))):
        set_setting(session, CHAVE_PASSO, seguinte or FIM)
        session.commit()
    return seguinte


def encerrar(session: Session) -> None:
    set_setting(session, CHAVE_PASSO, FIM)
    session.commit()


def inicio(session: Session) -> str:
    """Landing page: the wizard only while the instance is new and unfinished."""
    if get_setting(session, CHAVE_PASSO) == FIM:
        return "/searches"
    # Instances that predate the wizard already have searches.
    tem_busca = session.execute(select(Search.id).limit(1)).first() is not None
    return "/searches" if tem_busca else "/setup"


def _tem_telegram(session: Session) -> bool:
    if not get_setting(session, "telegram_token"):
        return False
    if get_setting(session, "telegram_chat_id"):
        return True
    com_grupo = select(Search.id).where(Search.archived.is_(False), Search.chat_id != "")
    return session.execute(com_grupo.limit(1)).first() is not None


def faltando(session: Session, cfg: Config) -> list[tuple[str, str]]:
    """(step, translated label) of what the bot needs to alert and does not have."""
    falta = []
    if not config_efetiva(session, cfg).gemini_api_key:
        falta.append(("ia", i18n._("IA")))
    if not _tem_telegram(session):
        falta.append(("telegram", i18n._("Telegram")))
    return falta
