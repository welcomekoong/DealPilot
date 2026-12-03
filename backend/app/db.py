from __future__ import annotations

from collections.abc import Generator
from typing import Any

from sqlalchemy import event, text
from sqlalchemy.engine import Engine
from sqlmodel import Session, create_engine

from app.config import Settings, get_settings


def _configure_sqlite_pragmas(dbapi_connection: Any, _connection_record: Any) -> None:
    cursor = dbapi_connection.cursor()
    try:
        cursor.execute("PRAGMA journal_mode=WAL;")
        cursor.execute("PRAGMA foreign_keys=ON;")
        cursor.execute("PRAGMA busy_timeout=5000;")
        cursor.execute("PRAGMA synchronous=NORMAL;")
    finally:
        cursor.close()


def create_db_engine(settings: Settings | None = None) -> Engine:
    cfg = settings or get_settings()
    db_file = cfg.sqlite_file_path()
    if db_file is not None:
        db_file.parent.mkdir(parents=True, exist_ok=True)

    url = cfg.resolved_database_url()
    connect_args = {"check_same_thread": False} if url.startswith("sqlite") else {}
    engine = create_engine(url, connect_args=connect_args, future=True)
    if url.startswith("sqlite"):
        event.listen(engine, "connect", _configure_sqlite_pragmas)
    return engine


_engine: Engine | None = None


def get_engine() -> Engine:
    global _engine
    if _engine is None:
        _engine = create_db_engine()
    return _engine


def reset_engine_cache() -> None:
    global _engine
    if _engine is not None:
        _engine.dispose()
    _engine = None


def get_session() -> Generator[Session]:
    with Session(get_engine()) as session:
        yield session


def check_db_ready(session_or_engine: Session | Engine | None = None) -> dict[str, object]:
    if isinstance(session_or_engine, Session):
        journal_mode = session_or_engine.exec(text("PRAGMA journal_mode;")).scalar()
        foreign_keys = session_or_engine.exec(text("PRAGMA foreign_keys;")).scalar()
        session_or_engine.exec(text("SELECT 1;")).scalar()
    else:
        target = session_or_engine or get_engine()
        with target.connect() as conn:
            journal_mode = conn.execute(text("PRAGMA journal_mode;")).scalar()
            foreign_keys = conn.execute(text("PRAGMA foreign_keys;")).scalar()
            conn.execute(text("SELECT 1;")).scalar()
    return {
        "ok": True,
        "journal_mode": str(journal_mode).lower() if journal_mode else "unknown",
        "foreign_keys": bool(foreign_keys),
    }
