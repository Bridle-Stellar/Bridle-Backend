# API Reference

Human-written reference for all routes in `app/routers/`. For error codes, rejection reasons, and SDK exceptions, see [`docs/ERRORS.md`](ERRORS.md).

## Authentication

- **Public (no API key):** `GET /health`, `GET /ready`, `GET /version`
- **Protected:** All other routes require an API key via `X-API-Key: <key>` or `Authorization: Bearer <key>` (when API key auth is enabled).

## Response headers

All responses carry `X-Content-Type-Options: nosniff`, and all except the API docs carry `Cache-Control: no-store`. See the README's "Security headers".

---

## Meta & Health (`app/routers/health.py`, `app/routers/metrics.py`)

### `GET /health`
Liveness probe. Auth: **None**.

```bash
curl -s http://localhost:8000/health
```
```json
{ "status": "ok" }
```

### `GET /version`
Build and runtime version info. Does not require a database. Auth: **None**.

```bash
curl -s http://localhost:8000/version
```
```json
{
  "version": "0.2.0",
  "commit_sha": "abc1234",
  "python_version": "3.12.7"
}
```

### `GET /ready`
Readiness probe checking `database`, `rpc` (including network passphrase and server-to-ledger clock drift), and `contract`. Auth: **None**. Returns `200` when ready, `503` otherwise.

```bash
curl -s http://localhost:8000/ready
```
```json
{
  "status": "ready",
  "checks": {
    "database": { "ok": true },
    "rpc": { "ok": true, "network_passphrase": "Test SDF Network ; September 2015" },
    "contract": { "ok": true, "contract_id": "C...", "version": "0.2.0", "supported_interface": "bridle-policy-v1", "version_check": "ok" }
  }
}
```

The reported drift is server UTC time minus the latest ledger close time.
Absolute drift above `READY_LEDGER_CLOCK_DRIFT_THRESHOLD_SECONDS` makes the
RPC readiness check fail. The setting defaults to 30 seconds; set it to `0`
to require an exact match.

### `GET /metrics`
Prometheus text exposition. Auth: **API Key**. Returns `404` when `METRICS_ENABLED=false`.

```bash
curl -s -H "X-API-Key: $API_KEY" http://localhost:8000/metrics
```

---

## Policy (`app/routers/policy.py`)

All `POST /policy/*` routes return an unsigned Soroban transaction envelope (`UnsignedTransactionEnvelope`) for the owner's wallet to sign and submit. This backend never holds the owner's key.

### `GET /policy`
Returns the contract's `get_policy()` and `get_spend_status()`. Query param `fresh=true` bypasses the short-TTL cache. Auth: **API Key**. Returns `502` if the chain cannot be read.

```bash
curl -s -H "X-API-Key: $API_KEY" "http://localhost:8000/policy?fresh=false"
```
```json
{
  "owner": "G...",
  "agents": ["G..."],
  "token": "C...",
  "daily_cap": 10000000,
  "per_call_max": 2000000,
  "kill_switch_active": false,
  "allowlist": [{ "destination": "G...", "category": "api" }],
  "spent_today": 0,
  "remaining_today": 10000000,
  "period_start": "2026-12-19T00:00:00Z",
  "fetched_at": "2026-12-19T12:00:00Z"
}
```

### `POST /policy/preview`
Simulates the contract's read-only `preview_spend` without writing anything on-chain or in the database. Auth: **API Key**. Returns `502` if the chain simulation fails.

```bash
curl -s -X POST -H "X-API-Key: $API_KEY" -H "Content-Type: application/json" \
  -d '{"agent_public_key":"G...","destination":"G...","amount":"1000000","token":"native"}' \
  http://localhost:8000/policy/preview
```
```json
{
  "outcome": "rejected",
  "reason": "ExceedsPerCallMax",
  "spent_today": null,
  "remaining_today": null
}
```

### Write-proxy endpoints (all return `UnsignedTransactionEnvelope`)

| Method & Path | Body Fields | Description |
| --- | --- | --- |
| `POST /policy/daily-cap` | `owner_public_key`, `daily_cap` | Build unsigned `update_daily_cap` tx. |
| `POST /policy/per-call-max` | `owner_public_key`, `per_call_max` | Build unsigned `update_per_call_max` tx. |
| `POST /policy/allowlist/add` | `owner_public_key`, `destination`, `category` | Build unsigned `add_allowlist_entry` tx. |
| `POST /policy/allowlist/remove` | `owner_public_key`, `destination` | Build unsigned `remove_allowlist_entry` tx. |
| `POST /policy/agents/add` | `owner_public_key`, `agent` | Build unsigned `add_agent` tx. |
| `POST /policy/agents/remove` | `owner_public_key`, `agent` | Build unsigned `remove_agent` tx (contract refuses removing last agent). |
| `POST /policy/kill-switch` | `owner_public_key`, `active` | Build unsigned `set_kill_switch` tx. |
| `POST /policy/ownership/transfer` | `owner_public_key`, `new_owner` | Step 1 of two-step ownership transfer. |
| `POST /policy/ownership/accept` | `pending_owner_public_key` | Step 2 of two-step ownership transfer. |

Example:
```bash
curl -s -X POST -H "X-API-Key: $API_KEY" -H "Content-Type: application/json" \
  -d '{"owner_public_key":"G...","daily_cap":"10000000"}' \
  http://localhost:8000/policy/daily-cap
```
```json
{
  "xdr": "AAAAAgAAA...",
  "network_passphrase": "Test SDF Network ; September 2015",
  "description": "Set daily cap to 10000000"
}
```

---

## Relay (`app/routers/relay.py`)

### `POST /relay/prepare`
Runs local policy pre-check and returns unsigned authorization entries for `check_and_record_spend` and SEP-41 `transfer`. Auth: **API Key**.

```bash
curl -s -X POST -H "X-API-Key: $API_KEY" -H "Content-Type: application/json" \
  -d '{"agent_public_key":"G...","destination":"G...","amount":"1000000","token":"USDC"}' \
  http://localhost:8000/relay/prepare
```
```json
{
  "destination": "G...",
  "amount": "1000000",
  "token": "C...",
  "network_passphrase": "Test SDF Network ; September 2015",
  "spend_auth_entry_xdr": "AAAA...",
  "spend_valid_until_ledger": 123456,
  "transfer_auth_entry_xdr": "AAAA...",
  "transfer_valid_until_ledger": 123456
}
```
Errors: `400` (invalid amount), `403` (rejected by policy pre-check), `502` (Soroban RPC simulation failed, `detail.error = "relay_simulation_failed"`), `504` (Soroban RPC timed out, `detail.error = "relay_rpc_timeout"`). RPC failures write no transaction row.

### `POST /relay/submit`
Verifies and submits signed authorization entries. Calls `check_and_record_spend` and, only if authorized, submits the SEP-41 `transfer`. Auth: **API Key**.

```bash
curl -s -X POST -H "X-API-Key: $API_KEY" -H "Content-Type: application/json" \
  -d '{"agent_public_key":"G...","destination":"G...","amount":"1000000","token":"USDC","spend_auth_entry_xdr":"AAAA...","transfer_auth_entry_xdr":"AAAA..."}' \
  http://localhost:8000/relay/submit
```
Approved (`200 OK`):
```json
{
  "status": "approved",
  "transaction_id": "abc123...",
  "destination": "G...",
  "amount": "1000000",
  "token": "USDC",
  "payment_tx_hash": "deadbeef...",
  "contract_tx_hash": "cafebabe...",
  "spent_today": 1000000,
  "remaining_today": 9000000
}
```
Rejected (`403 Forbidden`):
```json
{
  "detail": {
    "status": "rejected",
    "transaction_id": "abc123...",
    "destination": "G...",
    "amount": "1000000",
    "token": "USDC",
    "rejection": {
      "reason": "daily_cap_exceeded",
      "message": "Daily spend cap exceeded."
    }
  }
}
```
Errors: `400` (invalid amount/XDR/mismatch), `403` (policy rejection), `502` (Soroban RPC simulation failed with `detail.error = "relay_simulation_failed"`, or authorized on-chain but transfer delivery failed with `detail.error = "relay_delivery_failed"`), `504` (Soroban RPC timed out, `detail.error = "relay_rpc_timeout"`). RPC simulation failures and timeouts write no transaction row.

---

## x402 Relay (`app/routers/x402.py`)

### `POST /relay/x402/prepare`
Pre-checks an x402 payment and returns the unsigned `check_and_record_spend` entry and unsigned x402 payment transaction. Auth: **API Key**.

```bash
curl -s -X POST -H "X-API-Key: $API_KEY" -H "Content-Type: application/json" \
  -d '{"agent_public_key":"G...","pay_to":"G...","asset":"C...","amount":"1000000","max_timeout_seconds":60}' \
  http://localhost:8000/relay/x402/prepare
```
Errors: `400` (invalid amount or non-contract `asset`), `403` (rejected by pre-check), `502` (Soroban RPC prepare failure).

### `POST /relay/x402/authorize`
Submits the signed `check_and_record_spend` entry. Does **not** submit the x402 transfer (the API's facilitator settles it). Accepts an optional `settlement_tx_hash` (64 hex characters) if already known. Auth: **API Key**.

```bash
curl -s -X POST -H "X-API-Key: $API_KEY" -H "Content-Type: application/json" \
  -d '{"agent_public_key":"G...","pay_to":"G...","asset":"C...","amount":"1000000","resource":"https://paid.example/data","spend_auth_entry_xdr":"AAAA..."}' \
  http://localhost:8000/relay/x402/authorize
```
```json
{
  "status": "approved",
  "transaction_id": "abc123...",
  "contract_tx_hash": "cafebabe...",
  "settlement_tx_hash": null,
  "spent_today": 1000000,
  "remaining_today": 9000000,
  "resource_url": "https://paid.example/data"
}
```
Errors: `400` (including malformed `settlement_tx_hash`), `403` (see [`docs/ERRORS.md`](ERRORS.md)).

### `POST /relay/x402/settlement`
Reports the x402 settlement transaction hash back to Bridle after the facilitator settles. Only approved transactions are accepted. `settlement_tx_hash` must be a 64-character hexadecimal Stellar transaction hash; repeats with the same hash are idempotent, a different hash returns `409`. Auth: **API Key**. Returns the updated transaction row (same shape as `GET /transactions/{id}`), including `settlement_tx_hash`.

```bash
curl -s -X POST -H "X-API-Key: $API_KEY" -H "Content-Type: application/json" \
  -d '{"transaction_id":"abc123...","settlement_tx_hash":"cafebabe..."}' \
  http://localhost:8000/relay/x402/settlement
```
Errors: `400` (malformed hash or rejected transaction), `404` (unknown transaction), `409` (a different settlement hash is already recorded).

---

## Transactions (`app/routers/transactions.py`)

### `GET /transactions`
Paginated transaction log (newest first), including `agent_label` when a server-side label exists for the transaction's agent. Query params: `status` (`approved` | `rejected`), `destination`, `start_date`, `end_date` (ISO 8601), `limit` (1–200, default 50), `offset` (default 0). Auth: **API Key**.

```bash
curl -s -H "X-API-Key: $API_KEY" "http://localhost:8000/transactions?limit=10&offset=0"
```

### `GET /transactions/export`
Stream all matching transactions as CSV (`format=csv`, default) or JSON (`format=json`) without loading all rows into memory. Supports the same `status`, `destination`, `start_date`, and `end_date` filters as `GET /transactions`. Amounts are serialized as exact strings, and CSV cells starting with formula-injection characters (`=`, `+`, `-`, `@`, `\t`, `\r`) are prefixed with `'`. Auth: **API Key**.

```bash
curl -s -H "X-API-Key: $API_KEY" "http://localhost:8000/transactions/export?format=csv&status=approved" -o transactions.csv
curl -s -H "X-API-Key: $API_KEY" "http://localhost:8000/transactions/export?format=json" -o transactions.json
```

### `GET /transactions/summary`
Current UTC day spend summary from live on-chain policy. Auth: **API Key**.

```bash
curl -s -H "X-API-Key: $API_KEY" http://localhost:8000/transactions/summary
```

### `GET /transactions/summary/by-agent`
Per-agent spend summary: total spent and payment count per agent over a date range (only approved transactions). Query params: `start_date`, `end_date` (ISO 8601, optional). Results ordered by total spend descending. Auth: **API Key**.

```bash
curl -s -H "X-API-Key: $API_KEY" "http://localhost:8000/transactions/summary/by-agent"
```
```json
{
  "by_agent": [
    { "agent": "G...", "total_spent": 100000.0, "payment_count": 5 },
    { "agent": "G...", "total_spent": 50000.0, "payment_count": 2 },
    { "agent": null, "total_spent": 1000.0, "payment_count": 1 }
  ]
}
```

### `GET /transactions/stats`
Aggregate spend by destination and approval/rejection counts bucketed by `hour` or `day` (`bucket` query param). Auth: **API Key**.

```bash
curl -s -H "X-API-Key: $API_KEY" "http://localhost:8000/transactions/stats?bucket=day"
```

### `GET /transactions/{transaction_id}`
Fetch a single transaction by ID, including `agent_label` when set. Auth: **API Key**. Returns `404` if not found.

```bash
curl -s -H "X-API-Key: $API_KEY" http://localhost:8000/transactions/abc123
```

## Agent labels (`app/routers/agents.py`)

Labels are stored by agent address and appear as the nullable `agent_label` field in transaction responses. Labels are trimmed, control/format characters are removed, and the sanitized value must contain 1–64 characters. Auth: **API Key**.

| Method & Path | Body | Description |
| --- | --- | --- |
| `PUT /agents/{agent}/label` | `{"label":"Research bot"}` | Create or replace the agent's label. |
| `DELETE /agents/{agent}/label` | — | Remove the label; returns `404` if no label exists. |

```bash
curl -s -X PUT -H "X-API-Key: $API_KEY" -H "Content-Type: application/json" \
  -d '{"label":"Research bot"}' \
  http://localhost:8000/agents/G.../label
```
