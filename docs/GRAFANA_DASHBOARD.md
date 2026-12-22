# Grafana Dashboard

`docs/grafana-dashboard.json` is a Grafana 10+ dashboard that gives an
operator an instant operational view of a Bridle Backend instance. It
uses only the five real metrics that `GET /metrics` exposes; no external
data source is needed beyond Prometheus.

## Panels

The dashboard has three rows.

### Traffic

| Panel | What it shows |
|---|---|
| Request rate (by status class) | Requests/s grouped as 2xx, 4xx, 5xx and total. |
| Request rate by route | Requests/s per route template (never raw IDs as labels). |
| HTTP latency percentiles (all routes) | p50/p95/p99 of `bridle_http_request_duration_seconds` across all routes. |
| HTTP p95 latency by route | p95 latency per route template, to surface which endpoint is slow. |

### Payment decisions

| Panel | What it shows |
|---|---|
| Decisions in time range | Stat tiles: total approved and rejected counts in the selected range. |
| Decision outcome split | Pie chart: approved vs rejected share. |
| Rejection reasons | Donut chart: rejected decisions by `reason` label. |
| Decision rate over time | Approved and rejected decisions/s over time. |
| Rejection rate by reason | Per-reason rejection rate; spikes in `upstream_error` point to RPC problems. |

### Soroban RPC

| Panel | What it shows |
|---|---|
| RPC latency percentiles (all methods) | p50/p95/p99 across all RPC methods. |
| RPC p95 latency by method | Per-method p95; `sendTransaction` and `getTransactionStatus` dominate during `/relay/submit`. |
| RPC error rate by method | Errors/s per method from `bridle_rpc_errors_total`. |
| RPC error ratio by method | Errors / total calls per method; > 5% triggers a visual threshold marker. |

## Metrics used

Every panel queries one of these five metrics (all defined in `app/metrics.py`):

| Metric | Type | Labels |
|---|---|---|
| `bridle_http_requests_total` | Counter | `method`, `route`, `status` |
| `bridle_http_request_duration_seconds` | Histogram | `method`, `route` |
| `bridle_spend_decisions_total` | Counter | `outcome`, `reason` |
| `bridle_rpc_request_duration_seconds` | Histogram | `method` |
| `bridle_rpc_errors_total` | Counter | `method` |

Label cardinality is fixed and small. `route` is always a template such
as `/transactions/{transaction_id}`, never a real ID. `reason` is one of
`none` (approved), `destination_not_allowlisted`, `per_call_max_exceeded`,
`daily_cap_exceeded`, `kill_switch_active`, `chain_authorization_denied`,
or `upstream_error`. No addresses, amounts, keys, hashes or XDR appear as
labels anywhere.

## Importing into Grafana

1. In Grafana, open **Dashboards → Import**.
2. Upload `docs/grafana-dashboard.json` or paste its contents.
3. Select your Prometheus datasource when prompted (the input is called
   **Prometheus** and expects the datasource that scrapes this backend's
   `/metrics` endpoint).
4. Click **Import**.

The dashboard UID is `bridle-backend-v1`. If you already have a dashboard
with that UID, change it in the JSON before importing to avoid a conflict.

## Prometheus scrape configuration

Configure Prometheus to scrape `/metrics` with an API key. The endpoint
accepts the key as `Authorization: Bearer <key>` or `X-API-Key: <key>`.
Issue the scraper its own key (see README, "Authentication and rate
limits") so you can revoke it independently.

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

## Suggested alerts

The following are starting points; tune thresholds to your workload.

```yaml
groups:
  - name: bridle
    rules:
      - alert: BridleRpcErrorRateHigh
        expr: |
          sum by (method) (rate(bridle_rpc_errors_total[5m]))
            /
          sum by (method) (rate(bridle_rpc_request_duration_seconds_count[5m]))
          > 0.05
        for: 2m
        labels:
          severity: warning
        annotations:
          summary: "Soroban RPC error ratio > 5% for method {{ $labels.method }}"

      - alert: BridleHighRejectionRate
        expr: |
          sum(rate(bridle_spend_decisions_total{outcome="rejected",reason="upstream_error"}[5m])) > 0.1
        for: 2m
        labels:
          severity: warning
        annotations:
          summary: "Bridle upstream_error rejection rate above 0.1/s"

      - alert: BridleHighP95Latency
        expr: |
          histogram_quantile(0.95,
            sum by (le) (rate(bridle_http_request_duration_seconds_bucket[5m]))
          ) > 10
        for: 5m
        labels:
          severity: warning
        annotations:
          summary: "Bridle HTTP p95 latency above 10s"
```
