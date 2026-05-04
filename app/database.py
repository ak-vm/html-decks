"""SQLAlchemy engine + session factory.

SQLite is used as the local database. We turn on WAL mode and a few
pragmas that make SQLite safe for FastAPI's threaded request model:

* ``journal_mode=WAL``  – many concurrent readers + one writer
* ``synchronous=NORMAL`` – good durability/perf trade-off with WAL
* ``foreign_keys=ON``    – enforce FK constraints
* ``busy_timeout=5000``  – wait up to 5s on a lock instead of failing fast

This gives us the "multi-threading" behaviour the user asked about while
keeping the database fully local (no server to deploy / firewall).
"""

from __future__ import annotations

from pathlib import Path

from sqlalchemy import create_engine, event
from sqlalchemy.engine import Engine
from sqlalchemy.orm import DeclarativeBase, sessionmaker

from app.config import PROJECT_ROOT, get_settings

settings = get_settings()


def _resolve_sqlite_url(url: str) -> str:
    """Make sure the parent directory of a sqlite:/// path exists."""
    if url.startswith("sqlite:///"):
        rel = url.replace("sqlite:///", "", 1)
        path = (PROJECT_ROOT / rel) if not Path(rel).is_absolute() else Path(rel)
        path.parent.mkdir(parents=True, exist_ok=True)
        return f"sqlite:///{path}"
    return url


DATABASE_URL = _resolve_sqlite_url(settings.database_url)

# check_same_thread=False is required because FastAPI may use the same
# connection across threads inside a single request scope. SQLAlchemy's
# pool serialises access correctly.
engine: Engine = create_engine(
    DATABASE_URL,
    connect_args={"check_same_thread": False} if DATABASE_URL.startswith("sqlite") else {},
    pool_pre_ping=True,
    future=True,
)


@event.listens_for(engine, "connect")
def _set_sqlite_pragmas(dbapi_connection, _connection_record):  # noqa: ANN001
    """Apply safe, fast pragmas on every new SQLite connection.

    Order matters: ``busy_timeout`` is set FIRST so the subsequent WAL
    pragma waits if another process (e.g. a sibling gunicorn worker)
    is initialising the database file at the same time. WAL is a
    persistent, database-wide setting, so we only flip it when it
    isn't already on — which makes the post-fork race a no-op.
    """
    if not DATABASE_URL.startswith("sqlite"):
        return
    cursor = dbapi_connection.cursor()
    try:
        cursor.execute("PRAGMA busy_timeout=5000;")
        try:
            current_mode = cursor.execute("PRAGMA journal_mode;").fetchone()
            if not current_mode or (current_mode[0] or "").lower() != "wal":
                cursor.execute("PRAGMA journal_mode=WAL;")
        except Exception:
            # Another worker is mid-flight; busy_timeout will have us
            # retry, but ignore residual races. WAL persists in the file.
            pass
        cursor.execute("PRAGMA synchronous=NORMAL;")
        cursor.execute("PRAGMA foreign_keys=ON;")
    finally:
        cursor.close()


SessionLocal = sessionmaker(
    bind=engine,
    autoflush=False,
    autocommit=False,
    expire_on_commit=False,
    future=True,
)


class Base(DeclarativeBase):
    """Declarative base for all ORM models."""


def get_db():
    """FastAPI dependency that yields a scoped DB session."""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
