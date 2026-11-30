"""Database engine/session setup (SQLite for the demo)."""
from __future__ import annotations

from sqlalchemy import create_engine, event, inspect, text
from sqlalchemy.orm import DeclarativeBase, sessionmaker

from .config import settings

_IS_SQLITE = settings.database_url.startswith("sqlite")

# check_same_thread is only meaningful for SQLite. Each worker thread still
# owns its own Session (see streams.py); this just lets the pool hand a
# connection to whichever thread asks.
connect_args = {"check_same_thread": False} if _IS_SQLITE else {}

engine = create_engine(settings.database_url, connect_args=connect_args)

if _IS_SQLITE:

    @event.listens_for(engine, "connect")
    def _sqlite_pragmas(dbapi_connection, _record) -> None:
        # WAL lets the request threads read while an agent worker writes, and
        # busy_timeout makes a concurrent writer wait instead of failing with
        # "database is locked".
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA journal_mode=WAL")
        cursor.execute("PRAGMA busy_timeout=5000")
        cursor.close()


SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False)


class Base(DeclarativeBase):
    """Base class for ORM models."""


def get_db():
    """FastAPI dependency yielding a request-scoped session."""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


# Columns added after the first release. create_all() never alters an existing
# table, so a pre-existing local SQLite file gets them via ALTER TABLE.
_ADDED_COLUMNS = {
    "incidents": {
        "evidence_json": "TEXT",
        "diagnosed_at": "DATETIME",
    }
}


def init_db() -> None:
    """Create tables for the registered models and add any missing columns."""
    from . import models  # noqa: F401  (registers the models on Base)

    Base.metadata.create_all(bind=engine)
    inspector = inspect(engine)
    with engine.begin() as conn:
        for table, columns in _ADDED_COLUMNS.items():
            existing = {c["name"] for c in inspector.get_columns(table)}
            for name, ddl_type in columns.items():
                if name not in existing:
                    conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {name} {ddl_type}"))
