"""Alembic migration environment.

The database URL and target metadata are sourced from the application itself, so
migrations always match the ORM models and the configured `.env`.
"""

from __future__ import annotations

from logging.config import fileConfig

from alembic import context
from lit_agent_studio.config import get_settings
from lit_agent_studio.db.models import Base

config = context.config

if config.config_file_name is not None:
    fileConfig(config.config_file_name)

# Offline mode renders SQL from this URL; online mode uses the app engine factory
# (which also handles Cloud SQL). For Cloud SQL, offline `--sql` isn't meaningful.
config.set_main_option("sqlalchemy.url", get_settings().database_url)

target_metadata = Base.metadata


def run_migrations_offline() -> None:
    """Emit SQL without a live DB connection (`alembic ... --sql`)."""
    context.configure(
        url=config.get_main_option("sqlalchemy.url"),
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        compare_type=True,
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    """Run migrations against a live database connection.

    Reuses the app's engine factory so migrations work in BOTH modes — local
    URL and Cloud SQL (connector + IAM auth) — without duplicating connection
    logic here.
    """
    from lit_agent_studio.db.session import get_engine

    connectable = get_engine()
    with connectable.connect() as connection:
        context.configure(
            connection=connection,
            target_metadata=target_metadata,
            compare_type=True,
        )
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
