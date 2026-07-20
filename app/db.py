"""Engine SQLite (WAL), sessoes e helpers de tempo."""
from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker

MADRID = ZoneInfo("Europe/Madrid")


def utcnow() -> datetime:
    """Agora em UTC, naive (padrao de persistencia do projeto)."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


def now_madrid() -> datetime:
    return datetime.now(MADRID)


def today_madrid() -> str:
    return now_madrid().strftime("%Y-%m-%d")


def make_engine(db_path: str):
    Path(db_path).parent.mkdir(parents=True, exist_ok=True)
    engine = create_engine(
        f"sqlite:///{db_path}",
        connect_args={"check_same_thread": False, "timeout": 30},
    )

    @event.listens_for(engine, "connect")
    def _pragmas(dbapi_conn, _record):
        cur = dbapi_conn.cursor()
        cur.execute("PRAGMA journal_mode=WAL")
        cur.execute("PRAGMA synchronous=NORMAL")
        cur.execute("PRAGMA busy_timeout=5000")
        cur.execute("PRAGMA foreign_keys=ON")
        cur.close()

    return engine


def make_session_factory(engine) -> sessionmaker:
    return sessionmaker(bind=engine, expire_on_commit=False)


def init_db(engine) -> None:
    from app.models import Base

    Base.metadata.create_all(engine)
