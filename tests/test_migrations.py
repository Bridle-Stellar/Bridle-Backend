"""
Alembic migrations (migrations/, app/migrations.py).

The schema the migrations build must be exactly what the ORM models
describe (no autogenerate diff), both for a fresh database and for a
database created by v0.1 with create_all, whose schema is snapshotted in
tests/fixtures/v0_1_schema.sql. Rows written by v0.1 must survive.
"""

import sqlite3
from pathlib import Path

from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import inspect, text
from sqlalchemy.ext.asyncio import create_async_engine

import app.models  # noqa: F401 - registers tables
from app.database import Base
from app.migrations import BASELINE_REVISION, alembic_config, migrate

V0_1_SCHEMA = Path(__file__).parent / "fixtures" / "v0_1_schema.sql"


def _head() -> str:
    head = ScriptDirectory.from_config(alembic_config()).get_current_head()
    assert head is not None
    return head


async def _state(engine) -> tuple[str | None, list, set[str]]:
    def read(connection):
        revision = MigrationContext.configure(connection).get_current_revision()
        diff = compare_metadata(MigrationContext.configure(connection, opts={"compare_type": True}), Base.metadata)
        return revision, diff, set(inspect(connection).get_table_names())

    async with engine.connect() as connection:
        return await connection.run_sync(read)


async def test_empty_database_migrates_to_head_matching_models(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'fresh.db'}")
    await migrate(engine)
    revision, diff, tables = await _state(engine)
    await engine.dispose()

    assert revision == _head()
    assert diff == []
    assert {"transactions", "contract_events", "sync_cursor", "alembic_version"} <= tables


async def test_v0_1_database_is_adopted_and_keeps_its_rows(tmp_path):
    db_file = tmp_path / "v0_1.db"
    with sqlite3.connect(db_file) as con:
        con.executescript(V0_1_SCHEMA.read_text(encoding="utf-8"))
        con.execute(
            "INSERT INTO transactions (id, destination, token, amount, status, source, created_at) "
            "VALUES ('tx1', 'GDEST', 'native', 5.0, 'APPROVED', 'relay', '2026-10-08 12:00:00')"
        )
        con.execute("INSERT INTO sync_cursor (id, last_ledger, updated_at) VALUES ('default', 123, '2026-10-08 12:00:00')")

    engine = create_async_engine(f"sqlite+aiosqlite:///{db_file}")
    await migrate(engine)
    revision, diff, _ = await _state(engine)
    async with engine.connect() as connection:
        tx = (await connection.execute(text("SELECT status, amount FROM transactions WHERE id = 'tx1'"))).one()
        cursor = (await connection.execute(text("SELECT last_ledger FROM sync_cursor"))).scalar_one()
    await engine.dispose()

    assert revision == _head()
    assert diff == []
    # v0.1 stored amount as float; migration 0002 converts to exact integer stroops.
    assert tx[0] == "APPROVED"
    assert int(tx[1]) == 5
    assert cursor == 123


async def test_migration_0002_downgrades_and_upgrades(tmp_path):
    """0002 converts amount to exact integer stroops; up and down both run."""
    db_file = tmp_path / "amount.db"
    engine = create_async_engine(f"sqlite+aiosqlite:///{db_file}")
    from alembic import command

    # Seed at 0001 (float column) with a value that is exactly representable.
    async with engine.begin() as connection:
        await connection.run_sync(lambda c: command.upgrade(alembic_config(c), "0001"))
    async with engine.begin() as connection:
        await connection.execute(
            text(
                "INSERT INTO transactions (id, destination, token, amount, status, source, created_at) "
                "VALUES ('small', 'GDEST', 'native', 5.0, 'APPROVED', 'relay', '2026-10-08 12:00:00')"
            )
        )

    # Upgrade to head (0002): column becomes Numeric(38,0) and value stays exact.
    await migrate(engine)
    async with engine.begin() as connection:
        # Insert a >2^53 integer that float cannot represent exactly.
        await connection.execute(
            text(
                "INSERT INTO transactions (id, destination, token, amount, status, source, created_at) "
                "VALUES ('big', 'GDEST', 'native', 9007199254740993, 'APPROVED', 'relay', '2026-10-08 12:00:00')"
            )
        )
    async with engine.connect() as connection:
        small = (await connection.execute(text("SELECT amount FROM transactions WHERE id = 'small'"))).scalar_one()
        big = (await connection.execute(text("SELECT amount FROM transactions WHERE id = 'big'"))).scalar_one()
    assert int(small) == 5
    assert int(big) == 9007199254740993

    # Downgrade back to 0001 then re-upgrade to head; small (representable)
    # value survives the round-trip.
    async with engine.begin() as connection:
        await connection.run_sync(lambda c: command.downgrade(alembic_config(c), "0001"))
    async with engine.begin() as connection:
        await connection.run_sync(lambda c: command.upgrade(alembic_config(c), "head"))
    async with engine.connect() as connection:
        small2 = (await connection.execute(text("SELECT amount FROM transactions WHERE id = 'small'"))).scalar_one()
    await engine.dispose()
    assert int(small2) == 5


async def test_migrate_is_idempotent(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'twice.db'}")
    await migrate(engine)
    await migrate(engine)
    revision, diff, _ = await _state(engine)
    await engine.dispose()
    assert revision == _head()
    assert diff == []


def test_baseline_revision_is_the_first_one():
    script = ScriptDirectory.from_config(alembic_config())
    base = script.get_base()
    assert base == BASELINE_REVISION


async def test_v0_1_snapshot_matches_baseline_schema(tmp_path):
    """The snapshot and revision 0001 describe the same schema: building
    each and comparing table/column/index definitions finds no difference."""

    def describe(connection):
        insp = inspect(connection)
        out = {}
        for table in sorted(t for t in insp.get_table_names() if t != "alembic_version"):
            columns = [(c["name"], str(c["type"]), c["nullable"]) for c in insp.get_columns(table)]
            indexes = sorted((i["name"], tuple(i["column_names"])) for i in insp.get_indexes(table))
            out[table] = (columns, indexes, insp.get_pk_constraint(table)["constrained_columns"])
        return out

    snap_file = tmp_path / "snap.db"
    with sqlite3.connect(snap_file) as con:
        con.executescript(V0_1_SCHEMA.read_text(encoding="utf-8"))
    snap = create_async_engine(f"sqlite+aiosqlite:///{snap_file}")

    from alembic import command

    built = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'built.db'}")
    async with built.begin() as connection:
        await connection.run_sync(lambda c: command.upgrade(alembic_config(c), BASELINE_REVISION))

    async with snap.connect() as a, built.connect() as b:
        assert await a.run_sync(describe) == await b.run_sync(describe)
    await snap.dispose()
    await built.dispose()
