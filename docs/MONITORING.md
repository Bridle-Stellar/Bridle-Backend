# Monitoring Guide

This guide documents Bridle Backend's Prometheus metrics, how to scrape the `/metrics` endpoint, example PromQL queries, and starter alert rules. For container deployment, health probes, and production settings, see [`docs/DEPLOYMENT.md`](DEPLOYMENT.md).

## Accessing `/metrics`

Bridle Backend exposes metrics in Prometheus text exposition format (`prometheus_client.CONTENT_TYPE_LATEST`) at:

```text
GET /metrics
```

### Authentication and configuration

- **Enabled by default:** Controlled by `METRICS_ENABLED` (default `true`). When set to `false`, `GET /metrics` returns `404 Not Found`.
- **API key required:** `/metrics` is a protected route. Authenticate using either `Authorization: Bearer <key>` or `X-API-Key: <key>`. Issue Prometheus its own dedicated API key with `python -m app.security new-key` and add only its SHA-256 digest to `BRIDLE_API_KEYS`.
- **Rate limits:** Requests to `/metrics` are subject to the per-IP (`RATE_LIMIT_PER_IP`, default `120` per `RATE_LIMIT_WINDOW_SECONDS`) and per-key (`RATE_LIMIT_PER_KEY`, default `60` per `RATE_LIMIT_WINDOW_SECONDS`) rate limits. Standard Prometheus scrape intervals (for example, `15s`–`30s`) stay well within the default limits.
- **Reverse proxy and TLS:** Terminate TLS at your reverse proxy so the API key does not travel in clear text. Set `FORWARDED_ALLOW_IPS` to your proxy's address so client IPs and per-IP rate-limit buckets remain accurate.
- **Single-process behavior:** Metrics are stored in-process in `prometheus_client`'s default registry. Counters reset to zero whenever the process restarts, and running multiple worker processes is not currently supported (see [`docs/DEPLOYMENT.md`](DEPLOYMENT.md)).
- **Label safety:** Every custom metric uses a small, fixed set of label values. HTTP routes are recorded by FastAPI route template (such as `/transactions/{transaction_id}`), never raw IDs or query strings. Stellar addresses, amounts, API keys, transaction hashes, and XDR payloads are never used as labels.
- **Health probes:** For liveness and readiness checks, use `GET /health` and `GET /ready`. Neither requires an API key or counts against rate limits; `/ready` caches its check results for `READY_CACHE_SECONDS` (default `2.0`).

### Example Prometheus scrape configuration

```yaml
scrape_configs:
  - job_name: bridle-backend
    metrics_path: /metrics
    scrape_interval: 15s
    authorization:
      type: Bearer
      credentials_file: /etc/prometheus/bridle_api_key  # raw key, not its SHA-256 digest
    static_configs:
      - targets: ["bridle.internal:8000"]
```

---

## Metrics Reference

All application metrics are defined in `app/metrics.py`.

| Metric | Type | Labels | Unit |
| --- | --- | --- | --- |
| `bridle_http_requests_total` | Counter | `method`, `route`, `status` | requests |
| `bridle_http_request_duration_seconds` | Histogram | `method`, `route` | seconds |
| `bridle_spend_decisions_total` | Counter | `outcome`, `reason` | payment attempts |
| `bridle_rpc_request_duration_seconds` | Histogram | `method` | seconds |
| `bridle_rpc_errors_total` | Counter | `method` | errors |

> **Note:** Because `GET /metrics` calls `prometheus_client.generate_latest()` on the default registry, standard Python runtime and garbage-collection metrics (such as `python_gc_*`, `python_info`, and `process_*` where supported by the OS) are also exposed alongside the five `bridle_*` metrics documented below.

### `bridle_http_requests_total`

- **Type:** `Counter`
- **Measures:** Total HTTP requests handled by the FastAPI application. Recorded in `request_context_middleware` (`app/logging_config.py`) for every request, including `/health`, `/ready`, `/metrics`, and unmatched paths.
- **Labels:**
  - `method` — HTTP method (for example, `GET`, `POST`).
  - `route` — FastAPI route template (for example, `/relay/prepare`, `/relay/submit`, `/relay/x402/prepare`, `/relay/x402/authorize`, `/transactions/{transaction_id}`, `/policy`, `/ready`, `/metrics`), or `unmatched` when no route matched.
  - `status` — HTTP response status code as a string (for example, `200`, `400`, `401`, `403`, `404`, `422`, `429`, `500`, `502`, `503`). Defaults to `500` if an unhandled exception escapes request handling.
- **Unit:** Count of HTTP requests (monotonically increasing; resets on process restart).
- **Interpretation:**
  - Use `rate()` or `increase()` rather than raw counter values.
  - Spikes in `status="401"` may indicate misconfigured or revoked API keys (including a broken Prometheus scrape credential) or unauthorized probing.
  - Spikes in `status="429"` indicate callers hitting `RATE_LIMIT_PER_IP` or `RATE_LIMIT_PER_KEY`.
  - Spikes in `status="502"` indicate Soroban RPC failures on `/policy`, `/relay/prepare`, `/relay/x402/prepare`, or a transfer delivery failure after on-chain authorization on `/relay/submit`.
  - Any `status="503"` on `route="/ready"` indicates a failing database, RPC, or contract readiness check.
  - High rates of `route="unmatched"` usually indicate client URL mistakes or external scanning.

### `bridle_http_request_duration_seconds`

- **Type:** `Histogram`
- **Measures:** End-to-end HTTP request handling duration in `request_context_middleware` (`app/logging_config.py`), measured with `time.perf_counter()`.
- **Labels:**
  - `method` — HTTP method.
  - `route` — FastAPI route template, or `unmatched`.
- **Unit:** Seconds.
- **Buckets and exposed series:**
  - Uses `prometheus_client`'s default buckets: `0.005, 0.01, 0.025, 0.05, 0.075, 0.1, 0.25, 0.5, 0.75, 1.0, 2.5, 5.0, 7.5, 10.0, +Inf`.
  - Prometheus exposes three series per label set:
    - `bridle_http_request_duration_seconds_bucket{method, route, le}` — cumulative count of requests completing within `le` seconds.
    - `bridle_http_request_duration_seconds_sum{method, route}` — cumulative duration of all observed requests in seconds.
    - `bridle_http_request_duration_seconds_count{method, route}` — total number of observed requests.
- **Interpretation:**
  - Track tail latency (`p95` / `p99`) with `histogram_quantile()` on the `_bucket` series, and average latency with `rate(..._sum) / rate(..._count)`.
  - Rising latency on `/relay/prepare`, `/relay/submit`, `/relay/x402/*`, or `/policy` typically reflects Soroban RPC latency (cross-check with `bridle_rpc_request_duration_seconds`).
  - Compare relay route latency against `REQUEST_TIMEOUT_SECONDS` (default `8.0` seconds). Because the highest finite default bucket is `10.0` seconds, latencies above `10.0` seconds fall into `le="+Inf"` and cannot be interpolated accurately beyond `10.0`.

### `bridle_spend_decisions_total`

- **Type:** `Counter`
- **Measures:** Payment attempts logged by the relay through `_log()` (`app/routers/relay.py`), covering both the standard relay (`/relay/prepare`, `/relay/submit`) and x402 (`/relay/x402/prepare`, `/relay/x402/authorize`) flows. Out-of-band transactions backfilled by the background sync worker do not increment this counter.
- **Labels:**
  - `outcome` — Payment decision status (`PaymentStatus` enum): `approved` or `rejected`.
  - `reason` — `none` when `outcome="approved"`; when `outcome="rejected"`, one of the `RejectionReason` enum values (see [`docs/ERRORS.md`](ERRORS.md)):
    - `destination_not_allowlisted`
    - `per_call_max_exceeded`
    - `daily_cap_exceeded`
    - `kill_switch_active`
    - `chain_authorization_denied`
    - `upstream_error`
- **Unit:** Count of logged payment attempts (monotonically increasing; resets on process restart).
- **Interpretation:**
  - Policy rejections (`destination_not_allowlisted`, `per_call_max_exceeded`, `daily_cap_exceeded`, `kill_switch_active`) reflect spending guardrails doing their job, though sudden spikes may indicate a misbehaving agent, an outdated allowlist, or an active kill switch.
  - `reason="chain_authorization_denied"` means a payment passed the local policy cache pre-check but was rejected by the on-chain `check_and_record_spend` call (for example, concurrent spend exhausting the daily cap, a recent policy change within `POLICY_CACHE_TTL_SECONDS`, or an unregistered agent).
  - `reason="upstream_error"` indicates the relay could not reach the policy contract during `submit_check_and_record_spend` (or a pre-check failed without a specific reason). Treat sustained increases as an operational incident.
  - Note: on `/relay/submit`, if `check_and_record_spend` succeeds on-chain but the subsequent SEP-41 transfer submission fails, the attempt is still recorded as `outcome="approved", reason="none"` while the endpoint returns HTTP `502`, because the spend was already authorized and recorded on-chain. Correlate with `bridle_http_requests_total{route="/relay/submit", status="502"}` to detect approved-but-undelivered transfers.

### `bridle_rpc_request_duration_seconds`

- **Type:** `Histogram`
- **Measures:** Latency of awaited Soroban RPC calls made through `SorobanContractClient` (`app/services/soroban_client.py`), instrumented by the `TimedRpc` wrapper (`app/metrics.py`). Duration is recorded in a `finally` block, so both successful and failed RPC calls are observed. Non-coroutine attributes and `close()` are not wrapped.
- **Labels:**
  - `method` — Name of the awaited `SorobanServerAsync` method. Methods called by `SorobanContractClient` include `get_network`, `get_latest_ledger`, `get_events`, `simulate_transaction`, `prepare_transaction`, `load_account`, `send_transaction`, and `poll_transaction`.
- **Unit:** Seconds.
- **Buckets and exposed series:**
  - Custom buckets configured in `app/metrics.py`: `0.05, 0.1, 0.25, 0.5, 1, 2, 4, 8, 16, +Inf`.
  - Prometheus exposes three series per `method`:
    - `bridle_rpc_request_duration_seconds_bucket{method, le}` — cumulative count of calls completing within `le` seconds.
    - `bridle_rpc_request_duration_seconds_sum{method}` — cumulative duration of all observed calls in seconds.
    - `bridle_rpc_request_duration_seconds_count{method}` — total number of observed calls (both successful and failed).
- **Interpretation:**
  - Isolates Soroban RPC latency from local FastAPI/SQLite overhead.
  - `poll_transaction` naturally takes longer than read calls (`get_network`, `get_latest_ledger`, `simulate_transaction`) because it waits for ledger confirmation.
  - If p95 latency on simulation, preparation, or submission methods approaches `REQUEST_TIMEOUT_SECONDS` (default `8.0` seconds), relay requests are likely to time out and fail.
  - The `_count` series also acts as the total RPC call count per method, making it the denominator for computing RPC error ratios with `bridle_rpc_errors_total`.

### `bridle_rpc_errors_total`

- **Type:** `Counter`
- **Measures:** Total awaited Soroban RPC calls wrapped by `TimedRpc` (`app/metrics.py`) that raised an exception (incremented before the exception is re-raised).
- **Labels:**
  - `method` — Name of the awaited `SorobanServerAsync` method (same set of method names as `bridle_rpc_request_duration_seconds`).
- **Unit:** Count of failed RPC calls (monotonically increasing; resets on process restart).
- **Interpretation:**
  - Sustained increases indicate Soroban RPC outages, network connectivity issues, RPC rate limiting, or invalid RPC responses.
  - Compare against `bridle_rpc_request_duration_seconds_count` to calculate the per-method error ratio.
  - Errors in `get_network` affect `GET /ready`; errors in `get_events` or `get_latest_ledger` stall the background sync worker; errors in `simulate_transaction`, `prepare_transaction`, `send_transaction`, or `poll_transaction` directly impact payment preparation and submission.

---

## Example Prometheus Queries

All queries below use only metrics and labels defined in `app/metrics.py`.

### HTTP request rate by route and status

```promql
sum by (route, status) (rate(bridle_http_requests_total[5m]))
```

### HTTP 5xx error ratio across all routes

```promql
sum(rate(bridle_http_requests_total{status=~"5.."}[5m]))
/
sum(rate(bridle_http_requests_total[5m]))
```

### HTTP p95 latency by route (seconds)

```promql
histogram_quantile(
  0.95,
  sum by (route, le) (rate(bridle_http_request_duration_seconds_bucket[5m]))
)
```

### Readiness probe failures (`503`) over the last 5 minutes

```promql
sum(increase(bridle_http_requests_total{route="/ready", status="503"}[5m]))
```

### Spend decision rate by outcome and reason

```promql
sum by (outcome, reason) (rate(bridle_spend_decisions_total[5m]))
```

### Payment rejection ratio

```promql
sum(rate(bridle_spend_decisions_total{outcome="rejected"}[5m]))
/
sum(rate(bridle_spend_decisions_total[5m]))
```

### Soroban RPC p95 latency by method (seconds)

```promql
histogram_quantile(
  0.95,
  sum by (method, le) (rate(bridle_rpc_request_duration_seconds_bucket[5m]))
)
```

### Soroban RPC error ratio by method

```promql
sum by (method) (rate(bridle_rpc_errors_total[5m]))
/
sum by (method) (rate(bridle_rpc_request_duration_seconds_count[5m]))
```

---

## Alert Rule Examples

The following Prometheus rule file provides three practical starter alerts covering Soroban RPC failures, Soroban RPC latency, and relay upstream errors.

> **Illustrative thresholds:** All thresholds and `for` durations below are illustrative starting points, not officially prescribed production values. Tune them to your traffic volume, `REQUEST_TIMEOUT_SECONDS`, and service-level objectives.

```yaml
groups:
  - name: bridle-backend
    rules:
      - alert: BridleRpcErrorRateHigh
        expr: |
          (
            sum by (method) (rate(bridle_rpc_errors_total[5m]))
            /
            sum by (method) (rate(bridle_rpc_request_duration_seconds_count[5m]))
          ) > 0.05
          and
          sum by (method) (increase(bridle_rpc_errors_total[5m])) >= 3
        for: 5m
        labels:
          severity: critical
        annotations:
          summary: "High Soroban RPC error rate for {{ $labels.method }}"
          description: >-
            More than 5% of Soroban RPC calls to {{ $labels.method }} have
            raised errors over the last 5 minutes (at least 3 errors observed).

      - alert: BridleRpcLatencyHigh
        expr: |
          histogram_quantile(
            0.95,
            sum by (method, le) (rate(bridle_rpc_request_duration_seconds_bucket[5m]))
          ) > 4
          and
          sum by (method) (rate(bridle_rpc_request_duration_seconds_count[5m])) > 0
        for: 5m
        labels:
          severity: warning
        annotations:
          summary: "High Soroban RPC p95 latency for {{ $labels.method }}"
          description: >-
            p95 latency for Soroban RPC method {{ $labels.method }} has
            exceeded 4s for 5 minutes, approaching the default 8s
            REQUEST_TIMEOUT_SECONDS budget.

      - alert: BridleSpendUpstreamErrors
        expr: |
          sum(increase(bridle_spend_decisions_total{outcome="rejected", reason="upstream_error"}[5m])) >= 3
        for: 2m
        labels:
          severity: critical
        annotations:
          summary: "Bridle relay is rejecting payments due to upstream errors"
          description: >-
            At least 3 payment attempts were rejected with reason
            upstream_error over the last 5 minutes, indicating the relay could
            not reach the policy contract.
```

### What each alert detects

1. **`BridleRpcErrorRateHigh` (`critical`)**
   - **Trigger condition:** The exception rate for any Soroban RPC `method` exceeds an illustrative threshold of `5%` (`0.05`) over 5 minutes, with at least `3` errors in that window to avoid paging on a single transient failure at low traffic, sustained for `5m`.
   - **Why it matters:** Every policy read, payment preparation, on-chain spend authorization, transfer submission, and sync poll depends on Soroban RPC. Sustained RPC errors directly degrade `/policy`, `/relay/*`, `/ready`, and event syncing.

2. **`BridleRpcLatencyHigh` (`warning`)**
   - **Trigger condition:** The estimated 95th-percentile latency for any Soroban RPC `method` exceeds an illustrative threshold of `4` seconds (matching a configured histogram bucket boundary and half of the default `8.0`s `REQUEST_TIMEOUT_SECONDS`) while calls are actively occurring, sustained for `5m`.
   - **Why it matters:** A single relay flow performs multiple RPC round trips. Elevated RPC latency increases agent payment latency and is a leading indicator of request timeouts before hard failures appear. Note that `poll_transaction` naturally has higher latency than read methods, so you may want a separate threshold for it in production.

3. **`BridleSpendUpstreamErrors` (`critical`)**
   - **Trigger condition:** At least an illustrative `3` payment attempts are logged with `outcome="rejected"` and `reason="upstream_error"` within a 5-minute window, sustained for `2m`. Requiring `>= 3` avoids paging on a single transient RPC blip (since a single event remains in the `5m` window longer than `for: 2m`); low-volume deployments that want to alert on every occurrence can lower the threshold to `> 0`.
   - **Why it matters:** Unlike policy rejections (`destination_not_allowlisted`, `per_call_max_exceeded`, `daily_cap_exceeded`, `kill_switch_active`), `upstream_error` means the relay failed to reach the policy contract during `submit_check_and_record_spend`. Legitimate agent payments are being blocked by an infrastructure or RPC issue rather than spending policy.
