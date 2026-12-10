"""Runtime settings edited from the panel (Telegram token, error chat, offsets)."""

from __future__ import annotations

from sqlalchemy.orm import Session

from app.models import Setting


def get_setting(session: Session, key: str, default: str = "") -> str:
    row = session.get(Setting, key)
    return row.value if row is not None else default


def set_setting(session: Session, key: str, value: str) -> None:
    """Set a key without committing."""
    row = session.get(Setting, key)
    if row is None:
        session.add(Setting(key=key, value=value))
    else:
        row.value = value


def set_settings(session: Session, valores: dict[str, str | None]) -> None:
    """Set several keys in one commit, so a form is never half saved.

    Empty values are stored as "", which counts as unset.
    """
    for key, value in valores.items():
        set_setting(session, key, (value or "").strip())
    session.commit()
