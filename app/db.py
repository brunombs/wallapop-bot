"""SQLite engine (WAL), sessions and time helpers."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker

MADRID = ZoneInfo("Europe/Madrid")


def utcnow() -> datetime:
    """Current UTC time as a naive datetime, the format stored in the database."""
    return datetime.now(UTC).replace(tzinfo=None)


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
        # Must run before `journal_mode=WAL`: auto_vacuum only applies to an
        # empty file, and setting WAL writes the header, after which this
        # pragma is silently ignored. Existing databases get it from migration 010.
        # Setting it asks for the write lock even when nothing changes, and a new
        # connection would wait for whoever is writing.
        if cur.execute("PRAGMA auto_vacuum").fetchone()[0] != 2:
            cur.execute("PRAGMA auto_vacuum=INCREMENTAL")
        cur.execute("PRAGMA journal_mode=WAL")
        cur.execute("PRAGMA synchronous=NORMAL")
        # Overrides the connect timeout. Two threads write concurrently and the
        # longest transaction (a purge batch) must not cause "database is locked".
        cur.execute("PRAGMA busy_timeout=15000")
        cur.execute("PRAGMA foreign_keys=ON")
        # Without a limit the -wal file keeps the size of its largest peak.
        cur.execute("PRAGMA journal_size_limit=67108864")
        cur.close()

    return engine


# ~8 MB of 4 KB pages per call; the purge calls this once per batch.
PAGINAS_POR_DEVOLUCAO = 2000


def devolver_paginas(session) -> None:
    """Return pages freed by deletes to the OS via `incremental_vacuum`.

    Uses a raw cursor because SQLAlchemy raises `ResourceClosedError` on this
    pragma, and `fetchall()` because pysqlite otherwise frees a single page.
    """
    if session.get_bind().dialect.name != "sqlite":
        return
    cur = session.connection().connection.cursor()
    try:
        cur.execute(f"PRAGMA incremental_vacuum({PAGINAS_POR_DEVOLUCAO})")
        cur.fetchall()
    finally:
        cur.close()
    session.commit()


def make_session_factory(engine) -> sessionmaker:
    return sessionmaker(bind=engine, expire_on_commit=False)
