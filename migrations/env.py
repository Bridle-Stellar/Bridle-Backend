"""Alembic environment for Bridle Backend.

Two ways in:
- From app code or tests (app/migrations.py): a live synchronous
  Connection is passed in config.attributes["connection"] and used as is.
- From the `alembic` CLI: connects to DATABASE_URL (or sqlalchemy.url if
  set on the config) with the app's async driver.

Batch mode (SQLite-specific) is only applied when needed: SQLite cannot
ALTER most things in place, so batch mode copies the table. Postgres handles
ALTER natively and doesn't need batch mode.
"""

from __future__ import annotations

import asyncio
from logging.config import fileConfig

from alembic import context
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import create_async_engine

import app.models  # noqa: F401 - registers every table on Base.metadata
from app.config import get_settings
from app.database import Base

config = context.config
if config.config_file_name is not None and config.attributes.get("configure_logger", True):
    fileConfig(config.config_file_name, disable_existing_loggers=False)

target_metadata = Base.metadata


def _is_sqlite(url: str) -> bool:
    """Check if the database URL is for SQLite."""
    return url.startswith("sqlite")


def _configure(connection: Connection) -> None:
    url = config.get_main_option("sqlalchemy.url") or get_settings().database_url
    context.configure(
        connection=connection,
        target_metadata=target_metadata,
        render_as_batch=_is_sqlite(url),  # SQLite cannot ALTER most things in place; Postgres can
        compare_type=True,
    )
    with context.begin_transaction():
        context.run_migrations()


def _url() -> str:
    return config.get_main_option("sqlalchemy.url") or get_settings().database_url


async def _run_async() -> None:
    engine = create_async_engine(_url())
    async with engine.connect() as connection:
        await connection.run_sync(_configure)
        await connection.commit()
    await engine.dispose()


if context.is_offline_mode():
    url = _url()
    context.configure(url=url, target_metadata=target_metadata, literal_binds=True, render_as_batch=_is_sqlite(url))
    with context.begin_transaction():
        context.run_migrations()
elif (shared := config.attributes.get("connection")) is not None:
    _configure(shared)
else:
    asyncio.run(_run_async())
