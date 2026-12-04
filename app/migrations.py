"""
Database schema migrations (Alembic), run by the app at startup.

`migrate(engine)` brings the database to the latest revision:

- empty database: runs every migration from the start;
- database created by v0.1 (tables present, no alembic_version table,
  because v0.1 used Base.metadata.create_all): stamps it at revision
  0001, which is exactly that schema, then upgrades from there;
- already-migrated database: applies only newer revisions, if any.

Set DB_AUTO_MIGRATE=false to skip this and run `alembic upgrade head`
yourself as a deploy step (recommended once several app processes share
one database, so they don't race to migrate).
"""

from __future__ import annotations

import logging
from pathlib import Path

from alembic import command
from alembic.config import Config
from sqlalchemy import inspect
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import AsyncEngine

logger = logging.getLogger("bridle.migrations")

MIGRATIONS_DIR = Path(__file__).resolve().parent.parent / "migrations"
BASELINE_REVISION = "0001"
_V0_1_TABLES = {"transactions", "contract_events", "sync_cursor"}


def alembic_config(connection: Connection | None = None) -> Config:
    config = Config()
    config.set_main_option("script_location", str(MIGRATIONS_DIR))
    config.attributes["configure_logger"] = False  # keep the app's logging setup
    if connection is not None:
        config.attributes["connection"] = connection
    return config


def _upgrade(connection: Connection) -> None:
    config = alembic_config(connection)
    tables = set(inspect(connection).get_table_names())
    if "alembic_version" not in tables and _V0_1_TABLES <= tables:
        logger.warning("Found a v0.1 database without migration history; stamping it at revision %s.", BASELINE_REVISION)
        command.stamp(config, BASELINE_REVISION)
    command.upgrade(config, "head")


async def migrate(engine: AsyncEngine) -> None:
    async with engine.begin() as connection:
        await connection.run_sync(_upgrade)
