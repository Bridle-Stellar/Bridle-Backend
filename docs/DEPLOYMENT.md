# Deploying Bridle Backend

This guide covers running the backend as a container, the settings that
matter in production, monitoring, and backing up the SQLite database.
Everything here is about this repo's relay and API; deploying the Soroban
contract is covered in Bridle-Contract.

## What you need

- A deployed Bridle Contract instance (`BRIDLE_CONTRACT_ID`).
- A funded Stellar account for the relayer (`RELAYER_SECRET_KEY`). It only
  pays network fees; it cannot authorize spends (README, "Auth model").
  Fund it with just enough XLM for fees and watch its balance.
- A Soroban RPC endpoint for the same network (`SOROBAN_RPC_URL`,
  `NETWORK_PASSPHRASE`). `GET /ready` fails if the two disagree.
- At least one API key for your agents and dashboard (`BRIDLE_API_KEYS`).

## Run with Docker

```bash
cp .env.example .env      # fill in the values above
python -m app.security new-key   # or: docker run --rm bridle-backend python -m app.security new-key
docker build -t bridle-backend .
docker run -d --name bridle --read-only --tmpfs /tmp --env-file .env -p 8000:8000 -v bridle-data:/data bridle-backend
curl -s localhost:8000/ready
```

The image:

- is built and smoke-tested in CI on every PR (the `docker` job builds it,
  starts it against a stub Soroban RPC and checks `/health` and `/ready`);
- installs `requirements.lock` with `--require-hashes`;
- runs as an unprivileged user (uid/gid 10001), never root;
- supports a read-only root filesystem (`--read-only` / `read_only: true`);
  the only writable paths are explicit:
  - `/data`: persistent volume for the SQLite database (`/data/bridle.db`).
    Mount a volume or bind mount writable by uid/gid 10001.
  - `/tmp`: ephemeral tmpfs for SQLite temp files and library scratch
    space. Mount a writable tmpfs there, e.g. `--tmpfs /tmp`.
- defaults to `BRIDLE_ENV=production`, so `BRIDLE_AUTH_DISABLED=true` is
  refused at startup;
- has a `HEALTHCHECK` on `GET /health` (liveness). It deliberately does not
  use `/ready`, so an RPC outage does not get a healthy container restarted.
  Point your load balancer's readiness check at `/ready` instead;
- applies database migrations at startup (`DB_AUTO_MIGRATE=true`).

For local use, `docker compose up --build` does the same with
`BRIDLE_ENV=development`, publishes the port on 127.0.0.1 only, keeps
data in the `bridle-data` volume, and runs the container with
`read_only: true`, a `/tmp` tmpfs, and user `10001:10001`.

## Software bills of materials

When a GitHub release is published, CI generates CycloneDX 1.6 JSON SBOMs
for the backend Docker image dependencies and the SDK's installed dependency
environment. The release includes:

- `bridle-backend-<tag>.cdx.json`
- `bridle-sdk-<tag>.cdx.json`

The backend SBOM is generated from `requirements.lock`, the exact
hash-pinned dependency set installed by the Dockerfile. The SDK SBOM is
generated after installing the SDK into an isolated Python environment.

## Run on Kubernetes

Example Kubernetes manifests (Deployment, Service, ConfigMap, Secret) with
health and readiness probes correctly wired to `/health` and `/ready` are
provided in `k8s/example-deployment.yaml` and `k8s/example-service.yaml`.

**These examples are not production-hardened** and are meant for development
and testing only. See `k8s/README.md` for details on customization, scaling,
persistent data, monitoring, and production hardening.

## Production settings

For the full list of environment variables with types, defaults, and examples,
see [CONFIGURATION.md](CONFIGURATION.md).

| Setting | Recommendation |
|---|---|
| `BRIDLE_ENV` | `production` (the image's default) |
| `BRIDLE_API_KEYS` | One digest per client, so you can revoke one without the others. Never the keys themselves. |
| `CORS_ALLOW_ORIGINS` | Your dashboard's exact origin(s), comma-separated. Empty by default; `*` is refused in `production` and cannot be combined with `CORS_ALLOW_CREDENTIALS=true`. |
| `RATE_LIMIT_PER_IP` / `RATE_LIMIT_PER_KEY` | Defaults are 120 and 60 per minute. Size the per-key limit to your agent's real payment rate. |
| `LOG_FORMAT` | `json` (the default), for your log pipeline |
| `FORWARDED_ALLOW_IPS` | Your reverse proxy's address (read by uvicorn), so client IPs and per-IP limits are real |
| `DATABASE_URL` | SQLite (default) for single instance; Postgres for multi-instance scaling |
| `DB_AUTO_MIGRATE` | `true` for a single instance; `false` plus a migrate step if several processes share a database |

### Behind a reverse proxy

Terminate TLS at the proxy; the API key travels in a header and must not
cross the network in clear text. uvicorn trusts `X-Forwarded-For` only from
the addresses in `FORWARDED_ALLOW_IPS` (default `127.0.0.1`). If that does
not include your proxy, every request appears to come from the proxy and
all clients share one per-IP bucket.

### One process, one instance

Run a single worker process per instance (the image does). Three things
are per process today:

- rate-limit buckets, so N workers allow N times the configured rate;
- the background sync worker, so N workers would poll the chain N times;
- SQLite allows one writer at a time.

Scaling out needs a shared rate-limit store, a single sync-worker leader,
and Postgres. None of these exist yet; they are tracked as open issues.

### Postgres

Tested with PostgreSQL 14, 15, and 16. To use Postgres:

1. Install the driver: `pip install -r requirements.lock` (includes `asyncpg`)
   or locally: `pip install asyncpg`.
2. Point `DATABASE_URL` to your Postgres instance:
   ```
   DATABASE_URL=postgresql+asyncpg://user:password@host:5432/bridle
   ```
3. Run migrations as usual; the app handles both SQLite and Postgres
   automatically (batch mode for SQLite, native ALTER for Postgres).

Scaling to multiple processes requires Postgres plus a shared rate-limit
store and a single sync-worker leader (open issues).

## Database migrations

See README, "Database migrations". With the image, migrations run at
startup. To run them as a separate step:

```bash
docker run --rm --env-file .env -e DB_AUTO_MIGRATE=false -v bridle-data:/data bridle-backend alembic upgrade head
```

## Monitoring

- `GET /health`: liveness. Cheap, no dependencies.
- `GET /ready`: readiness. Database, RPC (and its network) and contract
  configuration. 503 with a per-check reason when something is wrong.
- `GET /metrics`: Prometheus text format. Requires an API key, sent as
  `X-API-Key` or `Authorization: Bearer <key>`. Issue the scraper its own key.

Metrics (labels are fixed sets; never addresses, amounts, keys or XDR):

| Metric | Labels | Meaning |
|---|---|---|
| `bridle_http_requests_total` | `method`, `route` (template), `status` | Requests handled |
| `bridle_http_request_duration_seconds` | `method`, `route` | Request latency |
| `bridle_spend_decisions_total` | `outcome`, `reason` | Every payment attempt the relay logged |
| `bridle_rpc_request_duration_seconds` | `method` | Soroban RPC latency per call |
| `bridle_rpc_errors_total` | `method` | RPC calls that raised |

Example Prometheus scrape job:

```yaml
scrape_configs:
  - job_name: bridle-backend
    metrics_path: /metrics
    authorization:
      type: Bearer
      credentials_file: /etc/prometheus/bridle_api_key   # the key, not its digest
    static_configs:
      - targets: ["bridle.internal:8000"]
```

Example alert rules are in [`ops/alerts.yml`](../ops/alerts.yml). Validate them
with `promtool check rules ops/alerts.yml`, then load them in Prometheus via
`rule_files`.

| Alert | Metric | Fires when |
|---|---|---|
| `BridleHttp5xxErrors` | `bridle_http_requests_total` | A route returns 5xx at a sustained rate for 5m |
| `BridleHttpLatencyHigh` | `bridle_http_request_duration_seconds` | p95 latency per route is above 5s for 10m |
| `BridleSpendUpstreamErrors` | `bridle_spend_decisions_total` | Payments are rejected with `reason="upstream_error"` for 5m |
| `BridleRpcErrors` | `bridle_rpc_errors_total` | An RPC method raises at a sustained rate for 5m |
| `BridleRpcLatencyHigh` | `bridle_rpc_request_duration_seconds` | p95 latency per RPC method is above 5s for 10m |

Adjust the 5s latency thresholds to your `REQUEST_TIMEOUT_SECONDS` (default
8 s). Also worth alerting on: `/ready` failing, and the relayer account's XLM
balance (neither has a metric here yet).

For the full metrics reference, PromQL examples, and starter Prometheus alert
rules, see [`docs/MONITORING.md`](MONITORING.md).

## Backing up the database

**What the database holds.** It is a log and cache: payment attempts,
raw contract events and the sync cursor. The contract on-chain is the
source of truth for policy and spend state, so losing the database never
loses funds or policy. It does lose the history the dashboard shows, and
the sync worker can only backfill events the RPC provider still retains,
which is a limited window.

### SQLite

Do not copy the file while the app is running. A plain `cp` can catch
it mid-write. Use SQLite's online backup instead, which is safe while the
app writes:

```bash
# inside the running container (python's sqlite3 module, no extra tools)
docker exec bridle python -c "import sqlite3; src = sqlite3.connect('/data/bridle.db'); dst = sqlite3.connect('/data/backup.db'); src.backup(dst); dst.close(); src.close()"
docker cp bridle:/data/backup.db ./bridle-$(date +%F).db
docker exec bridle rm /data/backup.db

# or, on a host with the sqlite3 CLI and the file on local disk
sqlite3 bridle.db ".backup 'bridle-backup.db'"
```

Schedule it (e.g. daily, by cron or your platform's job runner), keep
several generations, and store copies off the host.

**Restore.** Stop the app, replace `/data/bridle.db` with the backup, and
start it again. Migrations bring an older backup up to the current schema
at startup. Check with `GET /ready` and `GET /transactions`.

**Test your restores.** Opening a backup and running
`PRAGMA integrity_check;` should print `ok`.

### PostgreSQL

Use your platform's native Postgres backup tools (e.g. `pg_dump`,
AWS RDS snapshots, etc.). Migrations run on startup, so a point-in-time
restore will reach the current schema automatically.
