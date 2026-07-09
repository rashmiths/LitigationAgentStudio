"""Engine and session management — two connection modes.

* **Mode A (local / direct URL):** plain ``DATABASE_URL`` (psycopg). Used for
  local Postgres and tests.
* **Mode B (GCP Cloud SQL, IAM auth):** selected when
  ``CLOUD_SQL_INSTANCE_CONNECTION_NAME`` is set. Connects through the Cloud SQL
  Python Connector (pg8000) using IAM authentication via ADC — no password, no
  authorized networks, TLS handled by the connector. Matches the GCP stack.

Both are sync (the agent core is batch workers; sessions are opened only around
fast reads/writes, never held during OCR/LLM/HTTP — see the Agent loops).
"""

from __future__ import annotations

from contextlib import contextmanager
from functools import lru_cache
from typing import Iterator

from sqlalchemy import Engine, create_engine
from sqlalchemy.orm import Session, sessionmaker

from ..config import Settings, get_settings

_POOL = dict(
    pool_pre_ping=True, pool_size=5, max_overflow=10, pool_timeout=60, pool_recycle=1800
)


def _create_local_engine(settings: Settings) -> Engine:
    return create_engine(settings.database_url, future=True, **_POOL)


def _create_cloud_sql_engine(settings: Settings) -> Engine:
    from google.cloud.sql.connector import Connector, IPTypes

    ip_type = IPTypes.PRIVATE if settings.cloud_sql_ip_type == "private" else IPTypes.PUBLIC
    connector = Connector()  # uses ADC; kept alive by the creator closure below

    def getconn():  # type: ignore[no-untyped-def]
        return connector.connect(
            settings.cloud_sql_instance_connection_name,
            "pg8000",
            user=settings.cloud_sql_iam_user,
            db=settings.cloud_sql_database,
            enable_iam_auth=True,
            ip_type=ip_type,
        )

    return create_engine("postgresql+pg8000://", creator=getconn, future=True, **_POOL)


@lru_cache(maxsize=1)
def get_engine() -> Engine:
    """Return a cached engine — Cloud SQL mode if configured, else local."""
    settings = get_settings()
    if settings.use_cloud_sql:
        return _create_cloud_sql_engine(settings)
    return _create_local_engine(settings)


@lru_cache(maxsize=1)
def get_sessionmaker() -> sessionmaker[Session]:
    """Return a cached sessionmaker bound to the engine."""
    return sessionmaker(bind=get_engine(), expire_on_commit=False, future=True)


@contextmanager
def session_scope() -> Iterator[Session]:
    """Provide a transactional scope around a series of operations."""
    session = get_sessionmaker()()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def create_all() -> None:
    """Create all tables (dev convenience; use Alembic for real migrations)."""
    from .models import Base

    Base.metadata.create_all(get_engine())
