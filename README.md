# Bridle Backend

[![CI](https://github.com/Bridle-Stellar/Bridle-Backend/actions/workflows/ci.yml/badge.svg)](https://github.com/Bridle-Stellar/Bridle-Backend/actions/workflows/ci.yml)
[![Coverage](https://codecov.io/gh/Bridle-Stellar/Bridle-Backend/branch/main/graph/badge.svg)](https://codecov.io/gh/Bridle-Stellar/Bridle-Backend)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)

Off-chain relayer/middleware for **Bridle**: lets a human set spending
guardrails for an autonomous AI agent's crypto wallet on Stellar. This
repo sits between an AI agent's payment client and the destination
service, checks every payment attempt against on-chain policy (allowlist,
caps, kill switch) held by a separate Soroban contract ("Bridle
Contract"), and only forwards approved payments. It also ships a minimal
client SDK (`sdk/`): an agent calls `BridleClient.pay()` (or `fetch()`
for x402 APIs) instead of paying directly.

See the [documentation index](docs/README.md) for architecture notes, ADRs, guides, and translations.

**This backend contains no policy logic of its own.** The Soroban
contract is the sole source of truth; its `check_and_record_spend` call is
the final authority on every request. The local pre-check
(`app/services/policy_service.py`) is a latency optimization, never a
substitute — see Bridle Contract's own README for the actual enforcement
rules this backend mirrors for that pre-check.

**Verified contract interface.** Function names, return-value encodings
(`PolicySnapshot`, `SpendStatus`, `SpendOutcome`, `RejectReason`) and
event topics/data fields match Bridle-Contract's
[`docs/INTERFACE.md`](https://github.com/Bridle-Stellar/Bridle-Contract/blob/main/docs/INTERFACE.md)
at Contract commit `d7a560b`. The decoders in
`app/services/soroban_client.py` are tested against real XDR read back
from that contract's testnet deployment
(`CAICNEKY…VUK5`, see its
[`docs/DEPLOYMENTS.md`](https://github.com/Bridle-Stellar/Bridle-Contract/blob/main/docs/DEPLOYMENTS.md)):
`get_policy` and `get_spend_status` results, the `TransactionMeta` v4 of
one approved and one rejected `check_and_record_spend`, and the emitted
events. The fixtures are in `tests/fixtures/testnet_interface.py`. The
decoders are strict: an unexpected shape is an error, never a default.

## Compatibility

Bridle Backend and `bridle-sdk` are versioned together. Bridle Contract
releases separately with two numbers (see its
[`docs/VERSIONING.md`](https://github.com/Bridle-Stellar/Bridle-Contract/blob/main/docs/VERSIONING.md)):
a SemVer crate version (`version()`) and an integer interface revision
(`supported_interface()`, absent in `v0.1.0`, which means revision `1`).

| Backend | SDK (`bridle-sdk`) | Bridle Contract | Interface revision | Status | Notes |
|---|---|---|---|---|---|
| `0.2.0` (unreleased, `main`) | `0.2.0` | `v0.1.0` (`CAICNEKY…VUK5`) | `1` ([`INTERFACE.md`](https://github.com/Bridle-Stellar/Bridle-Contract/blob/main/docs/INTERFACE.md) at `d7a560b`) | **Supported (verified)** | Strict `ScVal` decoders and event ingestion verified against real testnet XDR (`tests/fixtures/testnet_interface.py`) in `tests/test_soroban_parsers.py`, `tests/test_policy_api.py`, and `tests/test_sync_worker.py`; write-proxy arg encoding for allowlist add and caps checked in `tests/test_policy_write_api.py`; in-process Backend + SDK flows verified in `tests/test_sdk_client.py`, `tests/test_relay_api.py`, `tests/test_x402_api.py`, and `sdk/tests/`; one recorded opt-in testnet run against `d7a560b` wasm ([docs/INTEGRATION_TESTING.md](docs/INTEGRATION_TESTING.md)). Requires Python 3.11+ (backend) and Python 3.10+ with `stellar-sdk>=15,<18` (SDK). |
| `0.2.0` (unreleased, `main`) | `0.2.0` | `v0.2.0` (`CB37KG4I…PTPU`, `0dd7106`) | `2` (`supported_interface() == 2`) | **Unsupported (untested)** | Contract `v0.2.0` is deployed on testnet under a new contract ID (not an in-place upgrade of `v0.1.0`). This backend still targets revision `1`: no `v0.2.0` XDR fixtures or testnet runs exist here, `GET /ready` reports `"version_check": "unavailable"` (`tests/test_ready.py`), and `v0.2.0` functions (`version`, `supported_interface`, `preview_spend` / `POST /policy/preview`, `cancel_ownership_transfer`, `extend_ttl`) are not implemented. |
| `0.2.0` (unreleased, `main`) | `0.2.0` | `main` (unreleased) | `3` (`supported_interface() == 3`) | **Incompatible (untested)** | Adds new `RejectReason` variants (`ExceedsAgentDailyCap`, `AgentPaused`) and loosening-delay / guardian / per-agent policy features not handled here. Strict decoding rejects unrecognized `RejectReason` variants with `SorobanCallError` (`tests/test_soroban_parsers.py`). |
| `0.1.0` (`6640a7e`) | `0.1.0` | `v0.1.0` (`CAICNEKY…VUK5`) | `1` (`d7a560b`) | **Superseded** | Pre-auth baseline without API keys, rate limits, `/ready`, `/metrics`, Alembic migrations, or x402. `bridle-sdk` `0.1.0` lacked `api_key` support and declared `stellar-sdk>=11` before `0.2.0` raised the floor to `stellar-sdk>=15` for `SOROBAN_CREDENTIALS_ADDRESS_V2` decoding. Upgrading a `0.1.0` SQLite database into `0.2.0` is verified in `tests/test_migrations.py`; `0.1.0` itself is not tested in CI. |
| Mixed (`0.1.0` ↔ `0.2.0`) | Mixed | Any | Any | **Unsupported (untested)** | CI only tests matching Backend and SDK versions from the same checkout (`tests/test_sdk_client.py`). Backend `0.2.0` requires `X-API-Key` on `/relay/*` (which SDK `0.1.0` cannot send unless `BRIDLE_AUTH_DISABLED=true`, refused in production); SDK `0.2.0`'s `fetch()` calls `/relay/x402/*`, which does not exist in Backend `0.1.0`. |

**What is untested:**

- **Contract `v0.2.0` (revision `2`) and revision `3`:** neither checked-in fixtures nor `tests/integration/` have been run against Contract `v0.2.0` (`CB37KG4I…PTPU`) or newer revisions. Do not point this backend at a `v0.2.0` contract expecting `version()` checks, `POST /policy/preview`, or verified compatibility.
- **Mixed Backend and SDK versions:** cross-version pairs (`0.1.0` ↔ `0.2.0`) are never tested in CI.
- **Unobserved v0.1.0 contract events and untested write-proxy routes:** `tests/fixtures/testnet_interface.py` holds real testnet XDR for `spend_approved`, `spend_rejected` (`ExceedsPerCallMax`, `KillSwitchActive`), `allowlist_entry_added`, and `kill_switch_toggled`; the other v0.1.0 events (`daily_cap_updated`, `per_call_max_updated`, `allowlist_entry_removed`, `agent_added`, `agent_removed`, `ownership_transfer_proposed`, `ownership_transferred`) have no recorded testnet fixtures here (all seven v0.1.0 `RejectReason` variants are covered with synthetic `ScVal`s in `tests/test_soroban_parsers.py`). Among write-proxy routes, `/policy/allowlist/add`, `/policy/daily-cap`, and `/policy/per-call-max` have unit tests (`tests/test_policy_write_api.py`) and `/policy/allowlist/add` + `/policy/kill-switch` ran in `tests/integration/`; `/policy/allowlist/remove`, `/policy/agents/*`, and `/policy/ownership/*` have no automated tests.
- **Live testnet on every PR and mainnet:** CI runs against a faked Soroban client and checked-in v0.1.0 XDR fixtures (`tests/integration/` is opt-in and has one recorded run against Contract `v0.1.0` `d7a560b`). Mainnet is untested, and Bridle Contract has no mainnet deployment.
- **Live x402 settlement:** `tests/test_x402_api.py` and `sdk/tests/test_x402_fetch.py` test the x402 routes and `BridleClient.fetch()` against mocked HTTP and RPC layers rather than a live x402 resource server or facilitator.

## Auth model

**Confirmed from Bridle Contract's README:** the *agent's own key*
authorizes every spend, via Soroban's native authorization framework —
not the relayer's. `check_and_record_spend` calls `agent.require_auth()`,
and the SEP-41 transfer the relayer submits afterward requires the same
from the agent as its "from". A signed Soroban authorization entry is
cryptographic proof the agent itself requested precisely this
destination/token/amount; the relayer can choose which spend to *ask* the
agent to sign and can submit the result, but cannot alter or reuse one.
It can't get a different spend signed either: the SDK decodes both entries
from `/relay/prepare` and refuses to sign unless they match the payment the
agent requested (see "Using the client SDK").

This backend's relayer key (`RELAYER_SECRET_KEY`) reflects that directly:

- It **can**: be the transaction's source account — paying the network
  fee and providing the sequence number — for a transaction carrying an
  authorization entry the agent has already signed.
- It **cannot**: authorize a spend or a transfer on its own. It is never
  the "agent" argument to `check_and_record_spend` and never the "from" of
  a transfer. A compromised relayer key can waste this account's XLM on
  fees; it cannot move funds or approve spends by itself.
- It also **cannot** change policy (cap, allowlist, kill switch, agents,
  ownership) — those require the contract owner's own wallet signature
  (see "Policy write proxy" below).

The agent's own secret key lives only in the agent's own process, via the
client SDK (`sdk/bridle_sdk`) — it is never sent to this backend. See
"The relay flow" below for exactly what *is* sent instead.

## The relay flow

Because the agent — not the relayer — must sign each invocation, a plain
"POST the payment, get paid" endpoint isn't possible: the agent has to
sign something before this backend can submit anything on its behalf.
The relay is a two-step exchange instead of a single call, and the
client SDK (`sdk/bridle_sdk`) hides both steps behind one `client.pay()`:

```
Agent's client (via bridle_sdk)                    Bridle Backend
        │                                                 │
        │  POST /relay/prepare {destination,amount,token} │
        ├────────────────────────────────────────────────▶│  local pre-check (fast reject if obviously doomed)
        │                                                  │  simulate check_and_record_spend + transfer on Soroban
        │◀────────────────────────────────────────────────┤  → two UNSIGNED authorization entries
        │                                                  │
        │  sign both entries locally with the agent's key  │
        │  (stellar_sdk.auth.authorize_entry — no network  │
        │   call needed to sign)                           │
        │                                                  │
        │  POST /relay/submit {..., signed entries}        │
        ├────────────────────────────────────────────────▶│  decode + cross-check entries against the request
        │                                                  │  re-run local pre-check
        │                                                  │  submit check_and_record_spend (final authority)
        │                                                  │  if Approved: submit the SEP-41 transfer
        │◀────────────────────────────────────────────────┤  → approved (with tx hashes) or a structured rejection
        │                                                  │  every attempt logged either way
```

This flow is not x402: the agent pays a destination address, and the
relay submits both calls. To pay an API that speaks x402 (HTTP 402 with a
`PAYMENT-REQUIRED` header), use `BridleClient.fetch()` instead; see
"Paying x402 APIs" below.

**Idempotency keys.** Clients can send an `Idempotency-Key` header on
`POST /relay/prepare` and `POST /relay/submit` so network retries do not
submit a payment twice. Repeating a request with the same key and body
within `IDEMPOTENCY_TTL_SECONDS` (default 24 hours) returns the stored
response without re-running the chain call; reusing a key on the same
endpoint with a different request body returns `409 Conflict`. Expired
keys are automatically cleaned up.

## Architecture

```
Agent's client (bridle_sdk; also as MCP, LangChain and CrewAI tools)
        │  /relay/prepare, /relay/submit
        │  (x402 APIs: /relay/x402/prepare, /relay/x402/authorize; steps 1-2
        │   only, the API's facilitator settles the transfer, see docs/X402_DESIGN.md)
        ▼
┌─────────────────────────── Bridle Backend ────────────────────────────┐
│  1. Local pre-check (app/services/policy_service.py)                  │
│     — fast rejection using a short-TTL cached policy snapshot         │
│  2. check_and_record_spend on Soroban (app/services/soroban_client)   │
│     — the final authority; always called, never skipped               │
│  3. SEP-41 transfer, agent-authorized (app/services/soroban_client)   │
│     — only reached after step 2 returns Approved                     │
│  Every attempt logged to the local DB regardless of outcome           │
└─────────────────────────────────────────────────────────────────────┘
        │                                   ▲
        ▼                                   │ background poll
  Destination account              Sync worker (app/services/sync_worker.py)
                                    backfills spends made outside the relay

Bridle Frontend (dashboard) ── reads only ──▶ /transactions/*, GET /policy (this repo)
                             ── policy changes ──▶ /policy/* → unsigned XDR
                                                    → signed by owner's wallet (e.g. Freighter)
                                                    → submitted directly to the network
```

## Tech stack

- Python 3.10+, FastAPI, fully async (this sits in a payment hot path)
- `stellar-sdk` for all Soroban RPC / transaction / authorization-entry work
- **SQLite** (default, zero-dependency): `aiosqlite` async driver
- **PostgreSQL** (optional, tested with Postgres 14, 15, 16): `asyncpg` async driver
- Schema managed by Alembic; migrations adapt automatically to the database
  (batch mode for SQLite, native ALTER for Postgres)

## Setup

```bash
python -m venv .venv
source .venv/bin/activate   # or .venv\Scripts\activate on Windows
pip install --require-hashes -r requirements.lock
pip install --no-deps -e sdk/  # optional, for local SDK development

cp .env.example .env
# edit .env: at minimum set BRIDLE_CONTRACT_ID and RELAYER_SECRET_KEY
python -m app.security new-key   # prints a key for clients and its digest for BRIDLE_API_KEYS

uvicorn app.main:app --reload
```

Then open http://127.0.0.1:8000/docs for interactive OpenAPI docs.

Or use the `Makefile` shortcuts: `make install` installs the locked dev
dependencies and the SDK, `make run` starts uvicorn with reload, and
`make lint`, `make type-check` and `make test` run the same checks as CI.

Or with Docker: `docker compose up --build` (local) or see
[docs/DEPLOYMENT.md](docs/DEPLOYMENT.md) for the production image, reverse
proxy settings, Prometheus metrics at `GET /metrics`, and SQLite backups.
Hit a setup or runtime error? See
[docs/TROUBLESHOOTING.md](docs/TROUBLESHOOTING.md).

A starter Grafana dashboard is at `docs/grafana-dashboard.json`; see
[docs/GRAFANA_DASHBOARD.md](docs/GRAFANA_DASHBOARD.md) for import steps
and a panel reference.

The database schema is managed by Alembic migrations (`migrations/`),
which the app applies at startup. See "Database migrations" below.

## Database migrations

At startup the app runs every pending migration (`app/migrations.py`), so
a fresh SQLite file or Postgres database needs no setup step. To run them
yourself as part of a deploy instead, which is what you want once several
app processes share one database, set `DB_AUTO_MIGRATE=false` and run:

```bash
alembic upgrade head      # uses DATABASE_URL
alembic current           # shows the database's revision
```

**Upgrading a v0.1 database.** v0.1 created its tables with
`create_all` and has no migration history. Revision `0001` is exactly that
schema (`tests/test_migrations.py` checks it against a snapshot of a real
v0.1 database in `tests/fixtures/v0_1_schema.sql`). On first start, the app
sees v0.1's tables without an `alembic_version` table, stamps the database
at `0001` without touching your rows, and then applies anything newer. To
do the same by hand with `DB_AUTO_MIGRATE=false`:

```bash
cp bridle.db bridle.db.bak   # back up first
alembic stamp 0001
alembic upgrade head
```

**Changing a model.** Edit `app/models.py`, then generate and review a
revision:

```bash
alembic revision --autogenerate -m "describe the change"
```

CI runs `alembic upgrade head && alembic check`, which fails if a model
change has no matching revision.

## Configuration

See `.env.example` for the full list with descriptions. Everything is an
environment variable — nothing chain- or network-specific is hardcoded.
Notable ones:

| Variable | Purpose |
|---|---|
| `BRIDLE_CONTRACT_ID` | The Bridle Contract instance this backend guards (one per deployment, v1) |
| `EXPECTED_CONTRACT_VERSION` | Expected `version()` reported by the contract (default `0.2.0`; empty skips version check) |
| `EXPECTED_CONTRACT_INTERFACE` | Optional expected `supported_interface()` reported by the contract (empty skips interface check) |
| `CONTRACT_VERSION_MISMATCH_ACTION` | `warn` (default) logs a warning on mismatch; `fail` fails startup and marks `/ready` as 503 |
| `RELAYER_SECRET_KEY` | This backend's fee-paying signing key — see "Auth model" |
| `SOROBAN_RPC_URL` / `NETWORK_PASSPHRASE` | Must point at the same network |
| `DATABASE_URL` | SQLite by default; any SQLAlchemy async URL works |
| `DB_AUTO_MIGRATE` | Apply Alembic migrations at startup (default `true`) |
| `AUTH_ENTRY_VALIDITY_LEDGERS` | How long a prepared authorization entry stays valid for the agent to sign and return (~5 min default) |
| `SYNC_POLL_INTERVAL_SECONDS` | How often the sync worker polls for new chain events |
| `POLICY_CACHE_TTL_SECONDS` | How long a policy snapshot is reused before re-reading the chain for the local pre-check |
| `IDEMPOTENCY_TTL_SECONDS` | How long (in seconds) an `Idempotency-Key` response is retained for `/relay/*` retries (default `86400`, 24 hours) |
| `BRIDLE_API_KEYS` | Comma-separated SHA-256 digests of accepted API keys (see "Authentication and rate limits") |
| `BRIDLE_API_KEY_SCOPES` | Comma-separated `<digest>:<scope>` pairs assigning `read`, `relay`, or `admin` scope per key (default scope is `read`) |
| `BRIDLE_ENV` | `development` (default), `test` or `production`; production refuses `BRIDLE_AUTH_DISABLED` |
| `BRIDLE_AUTH_DISABLED` | Development only: skip API key checks (logged as a warning) |
| `RATE_LIMIT_PER_IP` / `RATE_LIMIT_PER_KEY` / `RATE_LIMIT_WINDOW_SECONDS` | Request limits (defaults 120 per IP and 60 per key, per 60s) |
| `MAX_REQUEST_BODY_BYTES` | Maximum allowed HTTP request body size in bytes (default `1048576` / 1 MiB; larger bodies return 413) |
| `LOG_FORMAT` / `LOG_LEVEL` | `json` (default) or `text`; root log level |
| `GIT_COMMIT_SHA` | Optional Git commit SHA returned by `GET /version` |

## Authentication and rate limits

| Routes | API key | Rate limit |
|---|---|---|
| `/relay/*`, `/transactions/*` | required, `X-API-Key` header | per IP and per key |
| `/policy`, `/policy/*` | not required | per IP |
| `/metrics` | required (`X-API-Key` or `Authorization: Bearer`) | per IP and per key |
| `/health`, `/ready`, `/version`, `/docs`, `/openapi.json` | not required | none |

`/policy` stays open because it serves the contract's own public state and
its write routes only build *unsigned* transactions; it is still limited
per IP, since each call can cost an RPC round trip.

- **Keys.** `python -m app.security new-key` prints a new key and its
  SHA-256 digest. Give the key to the client; put only the digest in
  `BRIDLE_API_KEYS` (comma-separated for several clients). The service never
  stores a usable key, and startup fails if a value there is not a digest.
  Comparison is constant-time. With no digests configured, protected routes
  answer 401 to everyone.
- **Scopes.** Each key carries one of three scopes: `read`, `relay`, or
  `admin`. Scopes are hierarchical: `relay` implies `read`, and `admin`
  implies both. The default scope for any key not listed in
  `BRIDLE_API_KEY_SCOPES` is `read` (least privilege). Configure scopes
  with `BRIDLE_API_KEY_SCOPES` as a comma-separated list of `<digest>:<scope>`
  pairs:
  ```
  BRIDLE_API_KEY_SCOPES=<relay-key-digest>:relay,<admin-key-digest>:admin
  ```
  A dashboard that only reads `/transactions` needs a `read` key. An AI
  agent calling `/relay` needs a `relay` key. A key with no entry in
  `BRIDLE_API_KEY_SCOPES` defaults to `read`. A scope mismatch returns
  **403** with `{"error": "forbidden", "message": "..."}`.
- **401** for a missing or wrong key: `{"detail": {"error": "unauthorized", "message": "..."}}`
  with a `WWW-Authenticate: X-API-Key` header.
- **403** for a valid key with insufficient scope: `{"detail": {"error": "forbidden", "message": "..."}}`
- **429** over a limit: `{"detail": {"error": "rate_limited", "message": "...", "retry_after": 30}}`
  with a `Retry-After` header in whole seconds. The per-IP limit is checked
  before the key, so key guessing is limited too.
- Limits are token buckets held **in process memory**: they reset on
  restart and each worker process has its own. Behind a reverse proxy, run
  uvicorn with `--proxy-headers --forwarded-allow-ips=<proxy IP>` so the
  limit applies to the real client address, not the proxy's.
- **Local development** can set `BRIDLE_AUTH_DISABLED=true`. The service
  logs a warning at startup, and refuses to start if `BRIDLE_ENV=production`.

### Security headers

- `X-Content-Type-Options: nosniff` is on every response.
- `Cache-Control: no-store` is on every response except the API docs
  (`/docs`, `/redoc`, `/openapi.json`), so browsers and proxies don't keep
  policy, transaction or relay data. A route that sets its own
  `Cache-Control` keeps it.

The one exception is the plain-text `Internal Server Error` sent for an
unhandled exception, which is produced outside the middleware and carries
no data.

### Request IDs and logs

Every response has an `X-Request-ID` header (the caller's own value is kept
if it is 1-128 characters of `A-Z a-z 0-9 . _ -`). Logs are one JSON object
per line (`LOG_FORMAT=json`), and every line written during a request
carries its `request_id` (and `api_key_id`, the first 12 characters of the
key's digest, once authenticated). One `bridle.request` line per request
records method, path (never the query string), status and duration;
uvicorn's own access log is switched off in favor of it. Request bodies,
API keys and secret seeds are never logged, and a filter redacts any secret
seed or long base64 run (such as authorization-entry XDR) that reaches a
log message anyway.

## Running the sync worker

It starts automatically with the app (`SYNC_WORKER_ENABLED=true`, the
default) as a background asyncio task — no separate process to run. It
polls `getEvents` on the Soroban RPC endpoint every
`SYNC_POLL_INTERVAL_SECONDS` (default 5s), starting from a persisted
ledger cursor (`sync_cursor` table), and backfills any spend that
happened on-chain without going through `/relay/submit` (e.g. manual CLI
testing against the contract).

**Tuning:** lower the interval for a shorter window where an out-of-band
spend is missing from the dashboard, at the cost of more RPC calls;
raise it if you're hitting RPC rate limits. 5s is a reasonable starting
point for testnet development. Disable it entirely (`SYNC_WORKER_ENABLED=false`)
for tests or single-shot scripts — this is also what the test suite does.

## Endpoints

### Outbound contract-event webhooks

Webhook delivery is off by default. Set `WEBHOOK_ENABLED=true`, provide a comma-separated `WEBHOOK_URLS` list, and set `WEBHOOK_SECRET`. The backend sends JSON notifications for `spend_rejected` and `kill_switch_toggled` events discovered by the sync worker. Each request includes `X-Bridle-Event`, a unique `X-Bridle-Delivery`, and `X-Bridle-Signature: sha256=<HMAC-SHA256>` over the exact request body. Receivers should verify the signature with a constant-time comparison before processing the event.

Failed or non-2xx requests retry with capped exponential backoff. Every attempt's final status is retained in the `webhook_deliveries` database table. Webhook targets are checked before delivery: credentials, redirects, non-default ports, and hostnames resolving to private, loopback, link-local, multicast, reserved, or unspecified addresses are rejected to prevent SSRF.

Full request/response schemas are in `/docs` (OpenAPI, auto-generated
from `app/schemas.py`). Payments require signing, so they can't be
demonstrated with plain curl — use the SDK (see below) or the equivalent
snippet here. Everything else is a normal curl-able REST call.

### `GET /health`, `GET /ready`, and `GET /version` — probes and build info

`/health` is liveness: it answers `{"status": "ok"}` whenever the process
serves HTTP and checks nothing else. `/version` returns the running
application version, Git commit SHA (from `GIT_COMMIT_SHA`, or `null` if
unset), and Python runtime version without touching the database. `/ready` is
readiness: 200 when every check passes, 503 otherwise, same body either way:

```json
{"status": "ready", "checks": {
  "database": {"ok": true},
  "rpc": {"ok": true, "network_passphrase": "Test SDF Network ; September 2015"},
  "contract": {"ok": true, "contract_id": "C...", "version": "0.2.0", "supported_interface": "bridle-policy-v1", "version_check": "ok"}}}
```

- `database`: `SELECT 1` succeeds.
- `rpc`: the RPC answers `getNetwork` *and* serves the network
  `NETWORK_PASSPHRASE` names. A mismatch fails the check.
- `contract`: `BRIDLE_CONTRACT_ID` is set and is a valid contract address,
  and the deployed contract's `version()` and `supported_interface()` are
  queried (also checked at startup). `version_check` is `"ok"`, `"mismatch"`,
  or `"unavailable"` (for v0.1 contracts without those methods). On mismatch,
  a warning is logged; set `CONTRACT_VERSION_MISMATCH_ACTION=fail` to fail
  startup and return 503 from `/ready`.

### Compatibility

| Bridle Backend | Bridle Contract | `version()` / `supported_interface()` | Status |
|---|---|---|---|
| `0.2.x` | `0.2.0` | Detected at startup and exposed in `/ready` | Supported (default `EXPECTED_CONTRACT_VERSION=0.2.0`) |
| `0.2.x` | `0.1.0` | Not present on-chain (`version_check: "unavailable"`) | Supported with warning (`CONTRACT_VERSION_MISMATCH_ACTION=warn`) |

A failed check's `error` holds a short reason (only the exception type for
unexpected errors; details go to the log). Each check has a
`READY_CHECK_TIMEOUT_SECONDS` budget (default 3), and the result is reused
for `READY_CACHE_SECONDS` (default 2) so frequent probes don't each cost an
RPC call. Neither probe needs an API key or is rate limited.

### `POST /relay/prepare` + `POST /relay/submit` — the core relay

```python
from bridle_sdk import BridleClient, BridleRejected

client = BridleClient(relay_url="http://localhost:8000", agent_secret_key="S...")
try:
    result = client.pay(destination="GDEST...", amount="1000000", token="native")
    print(result.payment_tx_hash)
except BridleRejected as e:
    print(e.reason, e.message)  # e.g. "daily_cap_exceeded"
```

Approved (`/relay/submit` → 200):
```json
{"status": "approved", "transaction_id": "...", "payment_tx_hash": "...", "contract_tx_hash": "...", "spent_today": 1000000, "remaining_today": 9000000}
```

Rejected (403) — `rejection.reason` is one of `destination_not_allowlisted`,
`per_call_max_exceeded`, `daily_cap_exceeded`, `kill_switch_active`,
`chain_authorization_denied`, `upstream_error`:
```json
{"detail": {"status": "rejected", "transaction_id": "...", "rejection": {"reason": "daily_cap_exceeded", "message": "..."}}}
```

### `POST /relay/x402/prepare`, `POST /relay/x402/authorize` + `POST /relay/x402/settlement` — x402 payments

Used by `BridleClient.fetch()`; see [docs/X402_DESIGN.md](docs/X402_DESIGN.md).
`prepare` runs the local pre-check and returns the unsigned
`check_and_record_spend` entry plus the unsigned x402 payment transaction.
`authorize` submits the signed `check_and_record_spend` and answers like
`/relay/submit` (approved, or 403 with a `rejection`), except that
`payment_tx_hash` is null: the relay never submits the x402 transfer. The
paid API's facilitator settles it.

After settlement the client reports the facilitator's transaction hash with
`POST /relay/x402/settlement`
(`{"transaction_id": "...", "settlement_tx_hash": "<64 hex chars>"}`); the
hash is format-checked, stored on the approved transaction row and shown as
`settlement_tx_hash` in `/transactions` responses. `authorize` also accepts
an optional `settlement_tx_hash` if the hash is already known when the spend
is recorded. `BridleClient.fetch()` reports it automatically after a
successful settlement.

### Transaction log (read-only, for the dashboard)

```bash
curl "http://localhost:8000/transactions?status=rejected&limit=20"
curl "http://localhost:8000/transactions/export?format=csv&status=approved" -o transactions.csv
curl "http://localhost:8000/transactions/summary"
curl "http://localhost:8000/transactions/stats?bucket=day"
curl "http://localhost:8000/transactions/{id}"
```

### `GET /policy` — current on-chain policy (read-only)

The contract's own `get_policy()` and `get_spend_status()`, serialized
as-is for the dashboard: owner, registered agents, governed token, caps,
kill switch, the full allowlist with categories, and today's spend.
Amounts are JSON integers in the token's smallest unit (stroops for XLM).

```bash
curl "http://localhost:8000/policy"
curl "http://localhost:8000/policy?fresh=true"   # bypass the cache
```

```json
{
  "owner": "GD4IDHGFDQAOSFCXLXAK5FDNI5GHKLDZJEEC6Z7O5J5IMP3G5ATJ6OX4",
  "agents": ["GCPV6J54IAAW7YKYF23KOEVGIHXEU5UH4LRCB3KTPECGXLPCDWGXLL5M"],
  "token": "CDLZFC3SYJYDZT7K67VZ75HPJVIEUVNIXF47ZG2FB2RMQQVU2HHGCYSC",
  "daily_cap": 10000000000,
  "per_call_max": 3000000000,
  "kill_switch_active": false,
  "allowlist": [{"destination": "GD57XJTA237YNXWO6N3PAJKLZPIDKV77OJK7OCCFHVOZAOC6WQJ5OMDP", "category": "compute"}],
  "spent_today": 500000000,
  "remaining_today": 9500000000,
  "period_start": "2026-10-08T00:00:00Z",
  "fetched_at": "2026-10-08T15:30:00Z"
}
```

(Values are from the Contract's testnet deployment; see
`tests/fixtures/testnet_interface.py`.)

- **Caching.** By default this is served from the same short-TTL cache as
  the relay pre-check (`POLICY_CACHE_TTL_SECONDS`, default 2s);
  `fetched_at` says when the chain was actually read. Pass `?fresh=true`
  to read the chain now. Do that before acting on `kill_switch_active`,
  since a cached reading can be up to one TTL old.
- **Failure.** If the chain can't be read, or returns something the strict
  decoder doesn't recognize, the response is `502` and there is no policy
  in the body:
  `{"detail": {"error": "policy_unavailable", "message": "..."}}`. It never
  falls back to a default, and `?fresh=true` never falls back to a cached
  value.
- `remaining_today` can be negative if the owner lowered `daily_cap` below
  what was already spent today.

### Policy write proxy

The frontend never talks to the Soroban contract directly for policy
changes. It POSTs the intended change here, gets back an **unsigned**
transaction built with the owner as its source account, and has the
owner's wallet (e.g. Freighter) sign and submit it — which satisfies both
the transaction's own signature and the contract's `owner.require_auth()`
in one step, since Freighter signs any authorization entries bound to the
connected address as part of signing the transaction. This keeps all
contract-invocation logic in one place instead of duplicated in the
frontend.

```bash
curl -X POST http://localhost:8000/policy/daily-cap \
  -H "Content-Type: application/json" \
  -d '{"daily_cap": "50000000", "owner_public_key": "GOWNER..."}'
# → {"xdr": "AAAA...", "network_passphrase": "...", "description": "Set daily cap to 50000000"}
```

Same pattern for the rest of the owner-only contract calls, one endpoint
each: `POST /policy/per-call-max`, `POST /policy/allowlist/add`
(`{destination, category, owner_public_key}`), `POST /policy/allowlist/remove`
(`{destination, owner_public_key}`), `POST /policy/agents/add` /
`POST /policy/agents/remove` (`{agent, owner_public_key}`),
`POST /policy/kill-switch` (`{active, owner_public_key}`), and the
two-step `POST /policy/ownership/transfer` (`{new_owner, owner_public_key}`)
/ `POST /policy/ownership/accept` (`{pending_owner_public_key}`).

## Using the client SDK

```python
from bridle_sdk import BridleClient, BridleRejected

client = BridleClient(
    relay_url="http://localhost:8000",
    agent_secret_key="S...",
    api_key="brdl_...",  # issued by the relay's operator, sent as X-API-Key
    contract_id="C...",  # pin your Bridle Contract instance
    network_passphrase="Test SDF Network ; September 2015",
)
try:
    result = client.pay(destination="GDEST...", amount="1000000", token="native")
except BridleRejected as e:
    print(e.reason, e.message)
```

The SDK doesn't trust the relay to choose what it signs. Before signing,
it decodes both entries and raises `BridleVerificationError` (nothing
signed, nothing sent) unless the `transfer` is exactly `amount` to
`destination` on the requested token, the `check_and_record_spend` matches,
both are for this agent, and neither carries nested authorizations.
A refused key raises `BridleAuthError` and a 429 raises `BridleRateLimited`
(with `retry_after`); in both cases nothing was signed. `contract_id` and
`network_passphrase` are optional but recommended. They
also pin which contract runs the policy check and which network it's on.

`agent_secret_key` is the Stellar secret key for the agent identity
registered with Bridle Contract — see "Auth model" above for why the SDK
needs it and what it does with it (signs locally, never transmits it).
See `sdk/README.md` for the async variant and install instructions.

### Vercel AI SDK

JavaScript and TypeScript agents can use the HTTP API without the Python SDK.
The JSON tool descriptor and an executable `tool()` example are in
[docs/VERCEL_AI_SDK.md](docs/VERCEL_AI_SDK.md). The descriptor publishes
`POST /relay/prepare` only; private signing keys stay in the trusted signing
application and are never sent to the model or stored in the descriptor.

### Paying x402 APIs

```python
result = client.fetch("https://api.example.com/data", max_amount=100000)
print(result.response.json())
if result.payment:
    print(result.payment.contract_tx_hash, result.payment.settlement_tx_hash, result.payment.settlement)
```

`fetch()` makes the request. If the API answers 402 with x402 v2 payment
requirements for Stellar, Bridle's contract checks and records the spend
first. Only if the contract approves does the SDK sign the x402 payment and
retry the request, once. A rejection raises `BridleRejected` and nothing is
paid. `fetch_async()` is the async variant.

Know the limits before relying on it:

- **A gate and a record, not atomic enforcement.** The x402 transfer is
  settled by the API's facilitator, not by the Bridle contract. An honest
  SDK never signs a payment the contract rejected, but code holding the
  agent's key can still pay an x402 API directly. With `pay()`, the
  relay submits the payment itself.
- **Not atomic.** If settlement fails after approval, the spend stays
  recorded: the daily cap is consumed early, never exceeded.
- Only x402 v2, the `exact` scheme, and sponsored fees (what the Stellar
  scheme currently defines).

[docs/X402_DESIGN.md](docs/X402_DESIGN.md) has the protocol sources, the
full flow and the trust model, and
[examples/x402_demo](examples/x402_demo) is a testnet demo.

### LangChain, CrewAI and MCP

`bridle-sdk[langchain]` and `bridle-sdk[crewai]` give an agent Bridle's
policy and payment tools in those frameworks; see
[examples/agent_frameworks](examples/agent_frameworks).

`pip install "bridle-sdk[mcp]"` adds `bridle-mcp`, an MCP server that gives
an AI agent read-only policy tools and, if you opt in, `pay` and
`fetch_paid_url`. Each runs through the same on-chain check. Setup is in
[sdk/README.md](sdk/README.md#mcp-server).

## Testing

```bash
pip install --require-hashes -r requirements-dev.lock   # exact, hash-pinned versions CI uses
pip install --no-deps -e sdk/
ruff check . && ruff format --check .
mypy
pytest --cov
```

CI (`.github/workflows/ci.yml`) runs on every push to `main` and every pull
request:

- **backend** (Python 3.11, 3.12, 3.13): `ruff check`, `ruff format --check`,
  `mypy` (config in `mypy.ini`), and `pytest --cov`, which fails below the
  floor in `.coveragerc`.
- **sdk** (Python 3.10, 3.11, 3.12, 3.13): installs *only* `sdk/` and its
  `test` extra, checks that no server dependency is present, and runs
  `sdk/tests/`. This is what backs the SDK's `requires-python = ">=3.10"`.
  It then installs the `mcp` extra and runs the MCP server tests.
- **integrations** (Python 3.12, 3.13): installs the SDK with LangChain and
  CrewAI, type-checks the adapters and runs their tests.
- **sdk api reference**: builds the SDK's API docs from its docstrings with pdoc
  and uploads them as the `sdk-api-reference` artifact.
- **dependency audit**: `pip-audit` against both lock files.
- **docker image**: builds the `Dockerfile` with layer caching, runs the
  container against a stub Soroban RPC (`scripts/stub_soroban_rpc.py`), and
  fails unless `GET /health` and `GET /ready` answer 200. A broken `COPY`,
  a runtime dependency missing from `requirements.lock`, or a bad `CMD`
  fails here instead of at deploy time.

### Dependencies

`requirements.txt` (runtime) and `requirements-dev.txt` (tools) hold
readable version ranges. `requirements.lock` and `requirements-dev.lock`
are the exact, hash-pinned sets that CI installs. After changing a range,
regenerate both locks with [uv](https://docs.astral.sh/uv/):

```bash
uv pip compile requirements.txt --universal --python-version 3.11 --generate-hashes --no-header -o requirements.lock
uv pip compile requirements-dev.txt --universal --python-version 3.11 --generate-hashes --no-header -o requirements-dev.lock
```

(The two-line comment at the top of each lock says the same; keep it when
regenerating.) Dependabot opens weekly PRs for pip ranges, GitHub Actions
and the Docker base image.

### What the tests cover

- `tests/test_policy_service.py` — unit tests for the local pre-check,
  covering the same scenarios expected of the contract's own test suite
  (over cap, over per-call max, not allowlisted, kill switch on), with
  Soroban RPC fully mocked out.
- `tests/test_relay_api.py` — integration-style tests of the full
  `/relay/prepare` → sign → `/relay/submit` flow. Signing uses real
  `stellar_sdk` crypto against real, correctly-shaped unsigned
  authorization entries (`tests/conftest.py:FakeSorobanClient`), so the
  actual decode/validate/sign code paths run for real — only the network
  submission itself is faked. Covers approval, each rejection reason, and
  a tampered-amount request being caught before it reaches the chain.
- `tests/test_policy_cache.py` — unit tests for the policy cache's TTL
  arithmetic with a faked clock: hit inside the window, expiry at exactly
  `policy_cache_ttl_seconds`, refresh-after-write (`?fresh=true` /
  `invalidate()`) backing later cached reads, a failed chain read never
  leaving a default behind, and concurrent cold or expired reads sharing a
  single chain fetch.
- `tests/test_policy_api.py` — `GET /policy` from real testnet XDR to
  JSON, cache hit vs `?fresh=true`, kill switch on, allowlist
  serialization, and 502 on chain failure/timeout (never a default policy).
- `tests/test_soroban_parsers.py` — the contract-return and event decoders
  against real testnet XDR (`tests/fixtures/`), plus the malformed shapes
  they must refuse (e.g. a missing `kill_switch` is an error, not "off").
- `tests/test_sync_worker.py` — sync worker ingestion of real
  `spend_approved` / `spend_rejected` / policy events, including the
  contract `RejectReason` → API `rejection_reason` mapping and dedupe.
- `sdk/tests/test_verify_before_signing.py` — the SDK's signing step,
  including refusing tampered `/relay/prepare` entries (other destination,
  amount, token, function, signer, contract, network, or nested
  authorizations). `tests/test_sdk_client.py` runs the SDK against the real
  app in-process.
- `tests/test_x402_api.py`, `sdk/tests/test_x402_fetch.py` — the x402 routes
  and `fetch()`: a rejection means the x402 payment is never signed, an
  approval signs it exactly once, tampered payment transactions are refused,
  and the API key never reaches the paid API.
- `tests/test_security.py`, `tests/test_ready.py`, `tests/test_metrics.py`,
  `tests/test_migrations.py` — API keys, rate limits and security headers, readiness, metrics
  labels, and migrations (including upgrading a v0.1 database).
- `sdk/tests/test_mcp_server.py`, `test_agent_tools.py`,
  `test_integration_langchain.py`, `test_integration_crewai.py` — the agent
  tools through each framework's own interface.
- `tests/test_transactions_api.py` — filtering, pagination, and the
  summary/stats aggregate calculations against a seeded in-memory SQLite DB.

**Integration testing against real testnet:** `tests/integration/`
deploys a fresh Bridle Contract instance with Friendbot-funded throwaway
accounts, runs this backend over real HTTP, and drives it with the SDK:
`GET /policy`, an allowlist add through the write proxy, an approved
`pay()`, a per-call-max rejection, and the kill switch. It's skipped
unless you opt in:

```bash
BRIDLE_INTEGRATION=1 BRIDLE_CONTRACT_WASM=path/to/bridle_contract.wasm pytest tests/integration -v -s
```

See [docs/INTEGRATION_TESTING.md](docs/INTEGRATION_TESTING.md) for
building the wasm, the manual path against your own deployment, and the
recorded passing run.

**Latency note:** this sits in a payment hot path. `/relay/prepare` does a
policy read (usually cache-served) plus two simulate calls; `/relay/submit`
does another policy read plus two submit-and-poll cycles (one for
check_and_record_spend, one for the transfer), each of which waits for a
ledger to close. That is a consequence of the auth model (two
agent-signed, sequentially submitted on-chain calls), not something this
backend can optimize away.

Measured on 2026-12-04 from one machine against
`soroban-testnet.stellar.org` (15 calls each): an RPC round trip
(`getLatestLedger`) had a median of 331 ms (325–933 ms); `GET
/policy?fresh=true`, which reads the contract through the relay, 379 ms
(366–888 ms); a cache-served `GET /policy`, 8 ms. A full `pay()` has not
been timed separately; the six testnet integration tests, which include
contract deployment and several payments, took 59.5 s in total
(docs/INTEGRATION_TESTING.md). Treat calls well past
`REQUEST_TIMEOUT_SECONDS` (default 8 s, per HTTP call) as an RPC latency
signal to investigate.

## Project layout

```
app/
  main.py            FastAPI app, lifespan wiring (DB, Soroban client, sync worker)
  config.py          Environment-variable settings
  database.py        Async SQLAlchemy engine/session setup
  models.py          ORM models (Transaction, ContractEvent, SyncCursor)
  schemas.py         Pydantic request/response models (also the OpenAPI schema)
  deps.py            FastAPI dependency providers
  security.py        API key check, rate limits, security headers, `python -m app.security new-key`
  logging_config.py  JSON logs, request IDs, log redaction
  migrations.py      Runs Alembic at startup; adopts v0.1 databases
  metrics.py         Prometheus counters and histograms (no secrets in labels)
  routers/
    health.py        GET /health (liveness), GET /ready (readiness)
    metrics.py       GET /metrics (Prometheus; API key required)
    relay.py         POST /relay/prepare, POST /relay/submit
    x402.py          POST /relay/x402/prepare, /authorize, /settlement
    transactions.py  GET /transactions, /transactions/summary, /transactions/stats
    policy.py        GET /policy, POST /policy/* (owner-only contract calls, see above)
  services/
    soroban_client.py   All Soroban RPC interaction lives here — see its module docstring
    policy_service.py   Pure, testable local pre-check logic
    policy_cache.py     Short-TTL cache in front of policy reads (pre-check and GET /policy)
    sync_worker.py      Background polling loop
migrations/          Alembic environment and revisions (alembic.ini at the root)
sdk/
  bridle_sdk/
    client.py        BridleClient: pay(), fetch() and verify-before-signing
    x402.py          x402 v2 parsing and payment signing for fetch()
    tools.py         Agent tools shared by the adapters below
    mcp_server.py    bridle-mcp (extra: mcp)
    integrations/    LangChain and CrewAI tools (extras: langchain, crewai)
  tests/             SDK tests; run with only the SDK installed
tests/               Backend tests; tests/integration/ runs against testnet
examples/            x402_demo/, agent_frameworks/ (testnet only)
docs/                Documentation index (docs/README.md), ADRs, guides, and translations
```

## Non-goals (v1)

- No policy enforcement logic duplicated here — see the top of this file.
- No UI — that's Bridle Frontend; this repo only exposes APIs.
- No multiple concurrent contracts/agents-per-request-shape assumptions
  beyond what the contract itself supports — `BRIDLE_CONTRACT_ID` is a
  single value per deployment, and while the contract supports multiple
  registered agents (this backend accepts `agent_public_key` per request
  and logs it), there's no per-agent policy here — policy is global,
  matching the contract.

## Contributing

Module boundaries are kept deliberately narrow so a single well-scoped
issue shouldn't require understanding the whole system. Some starter
issues:

- Add a new rejection reason category (`app/models.py:RejectionReason` →
  handle it in `policy_service.py` → document it in this README's
  endpoint table).
- Add CSV export to `GET /transactions` (an `?format=csv` query param).
- Swap the `sync_cursor` single-row bookmark for per-contract cursors
  ahead of multi-contract support.

## License

MIT, see [LICENSE](LICENSE).
