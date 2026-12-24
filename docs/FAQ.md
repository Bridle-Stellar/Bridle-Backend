# FAQ

## For Operators

### Does Bridle Backend hold the owner's or agent's private key?
No. Policy changes (`POST /policy/*`) return **unsigned** transaction envelopes for the owner's wallet (e.g. Freighter) to sign and submit. Payment endpoints (`/relay/prepare`, `/relay/x402/prepare`) return **unsigned** authorization entries for the agent to sign locally.

### What happens if the Soroban RPC goes down?
- `GET /ready` returns `503 Service Unavailable` with `checks.rpc.ok = false`.
- `GET /policy` returns `502 Bad Gateway` — it never falls back to a default policy (since a defaulted kill switch would read as off).
- `POST /relay/submit` returns a structured `502` (`detail.error = "relay_simulation_failed"`) or `504` (`detail.error = "relay_rpc_timeout"`) with retry guidance and writes no transaction row if `check_and_record_spend` fails or times out. `/relay/x402/authorize` still returns `403` with `rejection.reason = "upstream_error"`.

### Why did `POST /relay/submit` return `502` after on-chain authorization?
`check_and_record_spend` succeeded and recorded the spend on-chain, but submitting the SEP-41 `transfer` failed. The transaction is logged in `/transactions` with `status=approved` and details of the delivery failure so an operator can follow up.

### Is the local database the source of truth?
No. The Soroban policy contract is authoritative for policy rules and daily spend. The database is a read-optimized mirror for dashboard queries and audit history.

## For Agent Developers

### Why is `/relay` split into `/prepare` and `/submit`?
Because the agent must sign its own Soroban authorization entries for both `check_and_record_spend` and the SEP-41 `transfer`. Splitting into two calls keeps the agent's secret key strictly on the client side. The Python SDK hides this behind `client.pay(...)`.

### How do I handle rejections in the SDK?
Catch `BridleRejected` and branch on `exc.reason` (e.g. `destination_not_allowlisted`, `per_call_max_exceeded`, `daily_cap_exceeded`, `kill_switch_active`, `chain_authorization_denied`, `upstream_error`).

### Is x402 payment enforcement atomic with settlement?
No. In x402, Bridle acts as a gate and on-chain record (`/relay/x402/authorize`), and the paid API's facilitator settles the transfer afterward. If the server fails to deliver after authorization, `BridleClient.fetch()` raises `X402PaymentFailed`.
