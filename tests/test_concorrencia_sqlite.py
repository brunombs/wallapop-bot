"""Integration regression for the lock between the HTTP accept and the Telegram commit."""

from __future__ import annotations

import threading

from sqlalchemy import create_engine, event

from app.db import make_session_factory
from app.models import Base, Notification
from app.settings_store import set_setting
from app.telegram import TelegramSender


class _Response:
    status_code = 200

    def json(self):
        return {"ok": True, "result": {"message_id": 777}}


class BlockingFakeTelegram:
    """Returns the accept only after another writer holds SQLite."""

    def __init__(self, writer_locked: threading.Event):
        self.calls = []
        self.accepted = threading.Event()
        self._writer_locked = writer_locked

    def post(self, url, json=None):
        self.calls.append({"url": url, "json": json})
        self.accepted.set()
        assert self._writer_locked.wait(1), "o escritor nao reteve o lock"
        return _Response()


def sqlite_session_factory(path, timeout: float):
    """Short-timeout factory so SQLite raises ``database is locked`` quickly."""
    engine = create_engine(
        f"sqlite:///{path}",
        connect_args={"check_same_thread": False, "timeout": timeout},
    )

    @event.listens_for(engine, "connect")
    def _pragmas(dbapi_conn, _record):
        cursor = dbapi_conn.cursor()
        cursor.execute("PRAGMA journal_mode=WAL")
        cursor.execute(f"PRAGMA busy_timeout={int(timeout * 1000)}")
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    Base.metadata.create_all(engine)
    return make_session_factory(engine), engine


def seed_pending_notification(sf) -> int:
    with sf() as session:
        set_setting(session, "telegram_token", "tok")
        row = Notification(chat_id="-100", reason="new", text="alerta")
        session.add(row)
        session.commit()
        return row.id


def hold_write_lock_until_persist_fails(sf, http, persist_locked, release_lock, writer_released):
    """Hold a write until the sender actually sees the SQLite lock."""

    def hold_lock():
        assert http.accepted.wait(1), "o Telegram nao aceitou a mensagem"
        with sf() as session:
            set_setting(session, "concurrency_lock", "held")
            session.flush()
            writer_locked.set()
            assert persist_locked.wait(1), "o sender nao encontrou o lock"
            assert release_lock.wait(1), "o sender nao liberou o escritor"
            session.rollback()
        writer_released.set()

    writer_locked = http._writer_locked
    return threading.Thread(target=hold_lock, name="sqlite-lock-holder")


def test_escritor_concorrente_nao_duplica_o_envio_ao_telegram(tmp_path):
    """Concurrent writers do not duplicate the Telegram POST."""
    sf, engine = sqlite_session_factory(tmp_path / "stress.db", timeout=0.05)
    notification_id = seed_pending_notification(sf)
    writer_locked = threading.Event()
    persist_locked = threading.Event()
    release_lock = threading.Event()
    writer_released = threading.Event()
    http = BlockingFakeTelegram(writer_locked)
    blocker = hold_write_lock_until_persist_fails(
        sf, http, persist_locked, release_lock, writer_released
    )

    @event.listens_for(engine, "handle_error")
    def _release_writer_after_real_lock(context):
        if "database is locked" in str(context.original_exception).lower():
            persist_locked.set()

    def wait_for_writer_release(_seconds):
        assert persist_locked.is_set(), "o retry aconteceu sem lock real"
        release_lock.set()
        assert writer_released.wait(1), "o escritor nao liberou o banco"

    sender = TelegramSender(sf, http=http, sleep=wait_for_writer_release)
    blocker.start()
    try:
        assert sender.step() == 1
        assert len(http.calls) == 1
        with sf() as session:
            row = session.get(Notification, notification_id)
            assert row.status == "sent"
            assert row.telegram_message_id == 777
    finally:
        release_lock.set()
        blocker.join(timeout=1)
        engine.dispose()

    assert not blocker.is_alive()
