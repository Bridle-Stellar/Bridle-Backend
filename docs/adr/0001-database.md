# ADR-0001: SQLite Default and Postgres Plan

**Status:** Accepted

## Context

Bridle Backend stores payment attempt logs, ingested Soroban contract events, and the event-sync cursor. Policy and spend truth live on-chain in Bridle Contract, so the database is an operational log and dashboard store rather than the source of financial truth. Early contributors and single-instance deployments need zero-dependency local setup without running a separate database server.

## Decision

Default `DATABASE_URL` to local SQLite (`sqlite+aiosqlite:///./bridle.db`) accessed through SQLAlchemy's async ORM (`app/database.py`, `app/models.py`) and managed by Alembic (`migrations/`). Keep the data layer free of SQLite-specific SQL so `DATABASE_URL` can later switch to `postgresql+asyncpg://...` without rewriting application queries.

## Consequences

- **Positive:** One-command local setup, simple Docker volume persistence (`/data/bridle.db`), and straightforward online backups via SQLite's backup API.
- **Limits:** SQLite allows one writer at a time, so production deployments must run a single worker process per instance (alongside per-process rate limits and sync worker).
- **Untested on Postgres:** `asyncpg` is not in `requirements.txt` or `requirements.lock`; Alembic migrations and `app/migrations.py` v0.1 schema adoption have only been run against SQLite in CI; and Postgres connection pooling, transaction isolation, and concurrent multi-process writes are untested.
- **Next steps:** Adding `asyncpg`, running migrations and tests against Postgres in CI, and pairing Postgres with shared rate limiting and sync-worker coordination are tracked in the [Postgres support issue](https://github.com/Bridle-Stellar/Bridle-Backend/issues?q=is%3Aissue+postgres).
