# Error Catalogue

This document maps HTTP status codes, API rejection reasons, and SDK exceptions to their causes and usual fixes. See [`docs/API.md`](API.md) for endpoint-specific usage.

## HTTP Status Codes

| Status | Endpoint(s) | Cause | Fix |
| --- | --- | --- | --- |
| `400 Bad Request` | `/relay/prepare`, `/relay/submit`, `/relay/x402/prepare`, `/relay/x402/authorize` | `amount` is not a positive integer string in the token's smallest unit. | Send a positive integer string (e.g. `"1000000"`). |
| `400 Bad Request` | `/relay/submit`, `/relay/x402/authorize` | `spend_auth_entry_xdr` or `transfer_auth_entry_xdr` cannot be decoded as valid XDR. | Resubmit unmodified base64 XDR returned by `/prepare` after signing. |
| `400 Bad Request` | `/relay/submit`, `/relay/x402/authorize` | Signed authorization invocation does not match the declared `agent_public_key`, `destination`/`pay_to`, `token`/`asset`, `amount`, or contract ID. | Sign the exact entries returned by `/prepare` for the same payload. |
| `400 Bad Request` | `/relay/x402/prepare`, `/relay/x402/authorize` | `asset` is not a valid SEP-41 token contract address (`C...`). | Pass the Stellar contract address (`C...`) from the x402 payment requirement. |
| `400 Bad Request` | `/relay/x402/authorize`, `/relay/x402/settlement` | `settlement_tx_hash` is not a 64-character hexadecimal Stellar transaction hash, or the transaction is not approved. | Pass the 64-hex settlement transaction hash reported by the facilitator for an approved x402 payment. |
| `404 Not Found` | `/relay/x402/settlement` | No transaction row exists for the given `transaction_id`. | Use the `transaction_id` returned by `/relay/x402/authorize`. |
| `409 Conflict` | `/relay/x402/settlement` | A different `settlement_tx_hash` is already recorded for this transaction. | Re-report the originally stored hash; settlement hashes are immutable. |
| `401 Unauthorized` | Protected routes (all except `/health` and `/ready`) | Missing or invalid `X-API-Key` / `Authorization: Bearer` header. | Provide a valid API key configured on the backend. |
| `403 Forbidden` | `/relay/prepare`, `/relay/submit`, `/relay/x402/prepare`, `/relay/x402/authorize` | Payment rejected by policy pre-check, on-chain policy check, or upstream contract call failure. | Inspect `detail.rejection.reason` in the table below. |
| `404 Not Found` | `/transactions/{transaction_id}` | No transaction row exists for the given `transaction_id`. | Verify the ID returned by `/relay/submit` or `/transactions`. |
| `404 Not Found` | `/metrics` | `METRICS_ENABLED` is `false` on the server. | Enable `METRICS_ENABLED=true` if Prometheus scraping is desired. |
| `422 Unprocessable Entity` | All routes with body/query validation | FastAPI/Pydantic request validation failed (missing required field or invalid type/pattern). | Check the request schema in [`docs/API.md`](API.md). |
| `429 Too Many Requests` | Rate-limited routes | Client exceeded the configured rate limit. | Wait for `Retry-After` seconds before retrying. |
| `502 Bad Gateway` | `/relay/prepare`, `/relay/submit` | Soroban RPC simulation or submission failed (`detail.error = "relay_simulation_failed"`). Nothing was recorded and no transaction row was written. | Check Soroban RPC health and retry. |
| `502 Bad Gateway` | `/relay/x402/prepare`, `/relay/x402/authorize` | Soroban RPC failed while preparing or submitting the x402 authorization entry (`SorobanCallError`). | Check Soroban RPC health and retry. |
| `502 Bad Gateway` | `/relay/submit` | Spend was authorized and recorded on-chain, but SEP-41 transfer delivery failed (`detail.error = "relay_delivery_failed"`). | Check the logged `transaction_id` in `/transactions` and Soroban RPC health before retrying; do not retry blindly. |
| `504 Gateway Timeout` | `/relay/prepare`, `/relay/submit` | The Soroban RPC call exceeded `REQUEST_TIMEOUT_SECONDS` (`detail.error = "relay_rpc_timeout"`). Nothing was recorded and no transaction row was written. | Check Soroban RPC health and retry in a few seconds. |
| `502 Bad Gateway` | `/policy` | Policy could not be read from the chain (or timed out). Never returns a default policy. | Check Soroban RPC connectivity and `BRIDLE_CONTRACT_ID`. |
| `503 Service Unavailable` | `/ready` | One or more readiness checks (`database`, `rpc`, `contract`) failed or timed out. | Inspect the `checks` object in the response body to see which dependency failed. |

## Policy / Contract Rejection Reasons (`RejectionReason`)

Returned inside `detail.rejection.reason` on `403 Forbidden` responses (and stored in `Transaction.rejection_reason`):

| Reason Code | Cause | Fix |
| --- | --- | --- |
| `destination_not_allowlisted` | The destination address is not on the contract allowlist. | Ask the policy owner to add the destination via `/policy/allowlist/add`. |
| `per_call_max_exceeded` | The requested `amount` exceeds the policy's `per_call_max`. | Reduce the payment amount or ask the owner to raise `per_call_max` via `/policy/per-call-max`. |
| `daily_cap_exceeded` | The requested `amount` plus `spent_today` exceeds `daily_cap`. | Wait for the daily period reset or ask the owner to raise `daily_cap` via `/policy/daily-cap`. |
| `kill_switch_active` | The policy kill switch is currently enabled. | Ask the owner to deactivate it via `/policy/kill-switch` before retrying. |
| `chain_authorization_denied` | On-chain `check_and_record_spend` returned unauthorized (e.g. policy changed after pre-check or agent not registered). | Check `detail.rejection.message` and `/policy?fresh=true`; ensure the agent is registered and within policy. |
| `upstream_error` | `/relay/x402/authorize` could not reach the policy contract during `submit_check_and_record_spend`, or a pre-check failed without a specific reason. `/relay/submit` reports RPC failures as structured `502`/`504` responses instead (`relay_simulation_failed` / `relay_rpc_timeout`) and writes no transaction row. | Verify Soroban RPC availability and retry. |

## SDK Exceptions (`sdk/bridle_sdk/exceptions.py`)

| Exception | Cause | Fix |
| --- | --- | --- |
| `BridleRejected` | Relay answered `403 Forbidden` with a structured rejection body (`reason`, `message`, `transaction_id`). | Branch on `exc.reason` using the `RejectionReason` table above. |
| `BridleUpstreamError` | Network failure, unexpected relay response, or 5xx error. | Inspect the error message and relay logs; retry with backoff if transient. |
| `BridleVerificationError` | Relay's `/prepare` response asked the agent to authorize something different from the requested payment. Nothing was signed or sent. | Do not retry blindly; investigate relay configuration or integrity. |
| `BridleAuthError` | Relay answered `401 Unauthorized`. | Check the SDK's configured API key. |
| `BridleRateLimited` | Relay answered `429 Too Many Requests`. | Wait `exc.retry_after` seconds (if provided) before retrying. |
