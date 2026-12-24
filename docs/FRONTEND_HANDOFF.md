# Frontend handoff: Bridle Backend 0.2.0

What changed for Bridle Frontend (the dashboard) between 0.1.0 and 0.2.0.
The full schemas are in the OpenAPI document at `/docs` and `/openapi.json`.

## Authentication (new, breaking)

| Route | Auth |
|---|---|
| `GET /transactions`, `/transactions/summary`, `/transactions/stats`, `/transactions/{id}` | **API key required** |
| `POST /relay/*`, `POST /relay/x402/*` | API key required (agents, not the dashboard) |
| `GET /metrics` | API key required (Prometheus, not the dashboard) |
| `GET /policy`, `POST /policy/*` (unsigned XDR builders) | No key; rate-limited per IP |
| `GET /health`, `GET /ready` | No key, no rate limit |

Send the key in the **`X-API-Key`** header. `Authorization: Bearer <key>`
is accepted too. Ask the operator for a key issued to the dashboard alone,
so it can be revoked without affecting agents.

A key in browser code is visible to anyone who can load the dashboard. If
the dashboard is public, call `/transactions/*` from your own server instead
of from the browser.

A missing or wrong key returns:

```
HTTP 401
WWW-Authenticate: X-API-Key
{"detail": {"error": "unauthorized", "message": "Missing or invalid API key. Send it in the X-API-Key header."}}
```

## Rate limits (new)

Defaults: 120 requests per minute per client IP on every route except
`/health` and `/ready`, and 60 per minute per API key on key-protected
routes. Operators can change both (`RATE_LIMIT_PER_IP`,
`RATE_LIMIT_PER_KEY`). Over the limit:

```
HTTP 429
Retry-After: 12
{"detail": {"error": "rate_limited", "message": "Too many requests for this ip. Retry after 12s.", "retry_after": 12}}
```

Wait `Retry-After` seconds before retrying. Avoid polling faster than you
need: `GET /policy` is served from a short cache unless you pass
`?fresh=true`.

## New routes

- **`GET /ready`**: readiness, for deployment health checks. 200 or 503,
  same body: `{"status": "ready" | "not_ready", "checks": {"database": {...}, "rpc": {...}, "contract": {...}}}`.
  You can use it for a "backend status" indicator. `GET /health` is
  unchanged.
- **`POST /relay/x402/prepare`, `/relay/x402/authorize`**: used by the SDK's
  `fetch()` to pay x402 APIs. The dashboard does not call them.
- **`GET /metrics`**: Prometheus. Not for the dashboard.
- **`POST /policy/preview`** is **not** in this release. It needs Bridle
  Contract v0.2 and comes later.

## Changed data

No existing response field was renamed or removed. Two things are new in
`/transactions` rows:

- x402 payments appear as normal `approved` rows with `payment_tx_hash:
  null` (the API's facilitator settles the transfer, not the relay) and
  `detail` starting with `"x402:"`. Show them as "authorized, settled by
  the API" rather than as missing a hash.
- Rejected x402 attempts look like any other rejection (`rejection_reason`).

### Amounts are exact decimal strings (issue #73)

Transaction amounts are integer stroops (token smallest units). To avoid
precision loss for values above 2^53, `amount` in `/transactions` items and
`total_spent` / `cap` / `remaining` / `approved_amount` in
`/transactions/summary` and `/transactions/stats` are now returned as
**decimal strings** (e.g. `"1000000"`), not JSON numbers. Parse them as
integers/big integers on the client; do not treat them as floats.

## Error format

Errors use FastAPI's `{"detail": ...}` envelope. `detail` is one of:

- an object `{"error": "<code>", "message": "..."}`: 401 `unauthorized`,
  429 `rate_limited` (plus `retry_after`), 502 `policy_unavailable` from
  `GET /policy`;
- a payment rejection (403 from the relay routes):
  `{"status": "rejected", "transaction_id": "...", "rejection": {"reason": "...", "message": "..."}}`;
- a string, for other 4xx/5xx (e.g. 404 `"Transaction not found"`);
- a list of validation errors, for 422.

Every response carries an **`X-Request-ID`** header. Show it in error
messages so users can quote it; operators can find the request in the logs
by it. You may send your own `X-Request-ID` (1-128 letters, digits, `.`,
`_` or `-`) and it is echoed back; anything else is replaced with a new ID.

## CORS

- Allowed origins: `CORS_ALLOW_ORIGINS`, comma-separated. The default is
  empty (no cross-origin requests allowed); set your dashboard's exact
  origin(s) (see `docs/DEPLOYMENT.md`). `*` is refused in `production` and
  cannot be combined with `CORS_ALLOW_CREDENTIALS=true`.
- All methods and request headers are allowed, so `X-API-Key` works from
  the browser.
- Exposed response headers: `X-Request-ID` and `Retry-After`. Your code can
  read both.
- Credentials (cookies) are disabled by default (`CORS_ALLOW_CREDENTIALS=false`).
