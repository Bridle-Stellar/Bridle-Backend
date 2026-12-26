# Configuration Reference

All runtime configuration for Bridle Backend is defined in [`app/config.py`](../app/config.py) as fields on the `Settings` model (`pydantic-settings`). Values are loaded from environment variables (or a `.env` file) case-insensitively by field name — for example, `bridle_contract_id` maps to `BRIDLE_CONTRACT_ID`.

See [`.env.example`](../.env.example) for a copy-paste template, and [`docs/DEPLOYMENT.md`](DEPLOYMENT.md) for production recommendations.

## Environment variables

| Env variable | Field | Type | Default | Example | When to change it |
| --- | --- | --- | --- | --- | --- |
| `SOROBAN_RPC_URL` | `soroban_rpc_url` | `str` | `"https://soroban-testnet.stellar.org"` | `https://soroban-rpc.mainnet.stellar.org` | Switching to a different Stellar network (e.g. mainnet or futurenet) or using a dedicated RPC provider. |
| `NETWORK_PASSPHRASE` | `network_passphrase` | `str` | `"Test SDF Network ; September 2015"` | `Public Global Stellar Network ; September 2015` | Whenever `SOROBAN_RPC_URL` points to a network other than testnet. `GET /ready` verifies the two match. |
| `BRIDLE_CONTRACT_ID` | `bridle_contract_id` | `str` | `""` | `CDLZFC3SYJYDZT7K67VZ75HPJVIEUVNIXF47ZG2FB2RMQQVU2HHGCYSC` | Required to run the backend for real. Set to the deployed Bridle Contract instance ID. |
| `RELAYER_SECRET_KEY` | `relayer_secret_key` | `str` | `""` | `S...` (never commit a real value) | Required to submit transactions. Secret seed for the relayer's fee-paying account. |
| `DATABASE_URL` | `database_url` | `str` | `"sqlite+aiosqlite:///./bridle.db"` | `postgresql+asyncpg://user:pass@host:5432/bridle` | Storing the SQLite file elsewhere (e.g. `/data/bridle.db` in Docker) or pointing to Postgres. |
| `DB_AUTO_MIGRATE` | `db_auto_migrate` | `bool` | `True` | `false` | Set to `false` to run `alembic upgrade head` as a separate deploy step instead of on startup. |
| `POLICY_CACHE_TTL_SECONDS` | `policy_cache_ttl_seconds` | `float` | `2.0` | `5.0` | Lower for fresher local pre-check snapshots; raise to reduce RPC reads. The on-chain check is always authoritative. |
| `AUTH_ENTRY_VALIDITY_LEDGERS` | `auth_entry_validity_ledgers` | `int` | `60` | `120` | Adjust the validity window (~5 min at ~5s/ledger) for agents to sign and return prepared auth entries from `/relay/prepare`. |
| `SYNC_POLL_INTERVAL_SECONDS` | `sync_poll_interval_seconds` | `float` | `5.0` | `15.0` | Lower to catch out-of-band spends faster; raise to reduce Soroban RPC polling load. |
| `SYNC_WORKER_ENABLED` | `sync_worker_enabled` | `bool` | `True` | `false` | Set to `false` to disable the background event-sync worker (e.g. in tests). |
| `WEBHOOK_ENABLED` | `webhook_enabled` | `bool` | `False` | `false` | Enable signed outbound notifications for `spend_rejected` and `kill_switch_toggled` events. |
| `WEBHOOK_URLS` | `webhook_urls` | comma-separated URLs | empty | `false` | Destination URLs. Local/private/link-local DNS addresses, credentials, redirects, and non-default ports are rejected. |
| `WEBHOOK_SECRET` | `webhook_secret` | string | empty | `false` | HMAC-SHA256 signing secret; required when webhooks are enabled. |
| `WEBHOOK_TIMEOUT_SECONDS` | `webhook_timeout_seconds` | float | `5` | `false` | Per-attempt outbound request timeout. |
| `WEBHOOK_MAX_ATTEMPTS` | `webhook_max_attempts` | int | `4` | `false` | Maximum attempts per URL, including the initial request. |
| `WEBHOOK_RETRY_BACKOFF_SECONDS` | `webhook_retry_backoff_seconds` | float | `1` | `false` | Initial exponential retry delay. |
| `WEBHOOK_RETRY_BACKOFF_CAP_SECONDS` | `webhook_retry_backoff_cap_seconds` | float | `30` | `false` | Maximum retry delay. |
| `CORS_ALLOW_ORIGINS` | `cors_allow_origins` | `str` (comma-separated) | `"*"` | `https://dashboard.example.com` | Always restrict in production to the exact origin(s) allowed to call the API from a browser. |
| `REQUEST_TIMEOUT_SECONDS` | `request_timeout_seconds` | `float` | `8.0` | `10.0` | Overall time budget for a single `/relay` call, including RPC round trips. Investigate RPC latency before raising. |
| `BRIDLE_ENV` | `bridle_env` | `Literal["development", "test", "production"]` | `"development"` | `production` | Set to `production` when deploying (`production` refuses unsafe switches like `BRIDLE_AUTH_DISABLED=true`), or `test` in test suites. |
| `BRIDLE_API_KEYS` | `bridle_api_keys` | `str` (comma-separated SHA-256 hex digests) | `""` | `e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855` | Required to authenticate requests to `/relay/*`, `/transactions/*`, and `/metrics`. Generate with `python -m app.security new-key`. |
| `BRIDLE_AUTH_DISABLED` | `bridle_auth_disabled` | `bool` | `False` | `true` | Development only, to skip API key checks locally. Logged as a warning and refused when `BRIDLE_ENV=production`. |
| `RATE_LIMIT_ENABLED` | `rate_limit_enabled` | `bool` | `True` | `false` | Set to `false` to disable in-memory per-process rate limiting (e.g. in tests or behind an external limiter). |
| `RATE_LIMIT_PER_IP` | `rate_limit_per_ip` | `int` (`>= 1`) | `120` | `240` | Tune allowed requests per client IP per `RATE_LIMIT_WINDOW_SECONDS` on routes other than `/health` and `/ready`. |
| `RATE_LIMIT_PER_KEY` | `rate_limit_per_key` | `int` (`>= 1`) | `60` | `120` | Size to your agent's real payment rate on protected routes per `RATE_LIMIT_WINDOW_SECONDS`. |
| `RATE_LIMIT_WINDOW_SECONDS` | `rate_limit_window_seconds` | `float` (`> 0`) | `60.0` | `30.0` | Adjust the window over which `RATE_LIMIT_PER_IP` and `RATE_LIMIT_PER_KEY` are measured. |
| `READY_CHECK_TIMEOUT_SECONDS` | `ready_check_timeout_seconds` | `float` (`> 0`) | `3.0` | `5.0` | Adjust the time budget for each dependency check in `GET /ready`. |
| `READY_CACHE_SECONDS` | `ready_cache_seconds` | `float` (`>= 0`) | `2.0` | `5.0` | Increase so frequent readiness probes don't each trigger an RPC call; set to `0` to disable caching. |
| `METRICS_ENABLED` | `metrics_enabled` | `bool` | `True` | `false` | Set to `false` to turn off Prometheus metrics at `GET /metrics` (requires an API key when enabled). |
| `LOG_LEVEL` | `log_level` | `str` | `"INFO"` | `DEBUG` | Set to `DEBUG` when troubleshooting, or `WARNING`/`ERROR` to reduce log volume. |
| `LOG_FORMAT` | `log_format` | `Literal["json", "text"]` | `"json"` | `text` | Set to `text` for easier local reading; keep `json` for structured log pipelines. |
