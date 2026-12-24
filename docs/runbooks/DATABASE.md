# Database Operations Runbook (SQLite)

This runbook covers backing up, restoring, migrating, and rolling back the
Bridle Backend SQLite database. For deployment overview and production
configuration, see [DEPLOYMENT.md](../DEPLOYMENT.md) and
[CONFIGURATION.md](../CONFIGURATION.md).

## What the database holds

The database stores a log and cache: payment attempts (`transactions`), raw
contract events (`contract_events`), and the event sync cursor (`sync_cursor`),
plus Alembic's `alembic_version` table. The on-chain Soroban contract is the
source of truth for policy and spend state. Losing the database never loses
funds or policy, but it does lose history shown by the dashboard, and the sync
worker can only backfill events that the RPC provider still retains.

## Postgres status

`DATABASE_URL` accepts any SQLAlchemy async URL, and the app code does not
import SQLite-specific types. However, **Postgres is currently untested**:

- The Postgres driver (`asyncpg`) is not included in `requirements.txt`.
- Alembic migrations have only been run against SQLite in CI.
- SQLite allows one writer at a time, and rate limits plus the sync worker are
  currently per-process.

Do not rely on Postgres in production until `asyncpg` is added and migrations
and tests are run against Postgres.

## Backing up SQLite

Do **not** copy the SQLite file with `cp` while the app is running; a plain
copy can catch the file mid-write and produce a corrupt backup. Use SQLite's
online backup API instead.

### In Docker

```bash
docker exec bridle python -c "import sqlite3; src = sqlite3.connect('/data/bridle.db'); dst = sqlite3.connect('/data/backup.db'); src.backup(dst); dst.close(); src.close()"
docker cp bridle:/data/backup.db ./bridle-$(date +%F).db
docker exec bridle rm /data/backup.db
```

### On a local host (Python `sqlite3`)

```bash
python3 -c "import sqlite3; src = sqlite3.connect('./bridle.db'); dst = sqlite3.connect('./bridle-backup.db'); src.backup(dst); dst.close(); src.close()"
```

### On a local host (`sqlite3` CLI)

```bash
sqlite3 ./bridle.db ".backup './bridle-backup.db'"
```

### Verify the backup

Run SQLite's integrity check on the backup copy and confirm it prints `ok`:

```bash
sqlite3 ./bridle-backup.db "PRAGMA integrity_check;"
```

Or with Python if the `sqlite3` CLI is not installed:

```bash
python3 -c "import sqlite3; c = sqlite3.connect('./bridle-backup.db'); print(c.execute('PRAGMA integrity_check;').fetchall()); c.close()"
```

Keep several backup generations (for example, daily backups) and store copies
off the host.

## Restoring SQLite

1. **Stop the application** so nothing writes to the database during restore:
   - Docker: `docker stop bridle`
   - Local: stop the uvicorn process.
2. **Keep a copy of the current database** (in case you need to inspect or
   revert):
   ```bash
   mv ./bridle.db ./bridle.db.before-restore
   ```
3. **Verify the backup** before putting it in place:
   ```bash
   sqlite3 ./bridle-backup.db "PRAGMA integrity_check;"
   ```
4. **Restore the backup file**:
   - Local:
     ```bash
     cp ./bridle-backup.db ./bridle.db
     ```
   - Docker (volume mounted at `/data`):
     ```bash
     docker cp ./bridle-backup.db bridle:/data/bridle.db
     ```
5. **Start the application**. If `DB_AUTO_MIGRATE=true` (the default),
   startup migrations bring an older backup up to the latest schema revision.
6. **Verify the service**:
   ```bash
   curl -s http://localhost:8000/ready
   curl -s -H "X-API-Key: <your-key>" http://localhost:8000/transactions
   ```

## Applying Alembic migrations safely

Alembic reads `DATABASE_URL` via `app.config` (not from `alembic.ini`) and
runs in batch mode (`render_as_batch=True` in `migrations/env.py`) so SQLite
table alterations work safely.

### How startup migrations work

By default (`DB_AUTO_MIGRATE=true`), `app/migrations.py` runs migrations on
startup:

- **Empty database**: runs every migration from revision `0001` to `head`.
- **v0.1 database** (has `transactions`, `contract_events`, and `sync_cursor`
  tables, but no `alembic_version` table): stamps it at baseline revision
  `0001` without recreating tables, then upgrades to `head`.
- **Already-migrated database**: applies only newer revisions, if any.

### Manual upgrade workflow

Recommended whenever you want explicit control over when schema changes run,
or if multiple processes share a database (set `DB_AUTO_MIGRATE=false`):

1. **Back up the database first** using one of the online backup commands
   above and verify it with `PRAGMA integrity_check;`.
2. **Check the current revision and migration history**:
   ```bash
   alembic current
   alembic history --verbose
   ```
3. **Preview the SQL (optional, offline mode)**:
   ```bash
   alembic upgrade head --sql
   ```
4. **Apply migrations**:
   - Local:
     ```bash
     alembic upgrade head
     ```
   - Docker (separate deploy step):
     ```bash
     docker run --rm --env-file .env -e DB_AUTO_MIGRATE=false -v bridle-data:/data bridle-backend alembic upgrade head
     ```
5. **Confirm the new revision and service health**:
   ```bash
   alembic current
   curl -s http://localhost:8000/ready
   ```

## Rollback steps

Choose the rollback path based on whether you need to preserve data written
after the upgrade:

### Option 1: Revert with Alembic downgrade

Use this when the previous revision's `downgrade()` is safe for your data and
you only want to step back schema revisions:

```bash
# Step back one revision
alembic downgrade -1

# Or target a specific revision ID
alembic downgrade <revision_id>

# Verify the active revision
alembic current
```

> **Warning:** Downgrading from revision `0001` (`alembic downgrade base`)
> drops the `transactions`, `sync_cursor`, and `contract_events` tables and
> deletes all local history. Only do that if you intend to wipe the database.

In Docker:

```bash
docker run --rm --env-file .env -e DB_AUTO_MIGRATE=false -v bridle-data:/data bridle-backend alembic downgrade -1
```

### Option 2: Restore from the pre-upgrade backup (safest)

If a migration failed partway through, dropped or transformed data, or the
downgrade cannot cleanly reverse the change:

1. Stop the application.
2. Replace `bridle.db` with the verified backup taken before the upgrade (see
   [Restoring SQLite](#restoring-sqlite) above).
3. Roll back the application image/code to the previous release with
   `DB_AUTO_MIGRATE=false` (so the old app does not attempt newer migrations).
4. Start the application and verify `GET /ready` and `alembic current`.
