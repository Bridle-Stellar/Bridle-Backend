# Architecture Overview

Bridle Backend sits between AI agents (or the dashboard frontend) and the Bridle Soroban policy contract on Stellar.

```mermaid
flowchart LR
    Agent["Agent / Python SDK"]
    Dashboard["Dashboard Frontend"]
    API["Bridle Backend (FastAPI)"]
    Cache["PolicyStateCache (TTL)"]
    DB["SQL Database (Transaction log)"]
    RPC["Soroban RPC"]
    Contract["Bridle Policy Contract"]
    Token["SEP-41 Token Contract"]
    PaidAPI["x402 Paid API & Facilitator"]

    Agent -->|"POST /relay/prepare, /submit"| API
    Agent -->|"POST /relay/x402/prepare, /authorize"| API
    Agent -->|"402 / PAYMENT-SIGNATURE"| PaidAPI
    Dashboard -->|"GET /policy, /transactions"| API
    Dashboard -->|"POST /policy/* (unsigned XDR)"| API

    API --> Cache
    API --> DB
    API --> RPC
    RPC --> Contract
    RPC --> Token
```

## Components

- **FastAPI routers (`app/routers/`):**
  - `relay.py` — two-step guarded payment relay (`/relay/prepare`, `/relay/submit`).
  - `x402.py` — x402 gate-and-record endpoints (`/relay/x402/prepare`, `/relay/x402/authorize`) and settlement-hash reporting (`/relay/x402/settlement`).
  - `policy.py` — read-only `GET /policy` and unsigned owner transaction builders (`POST /policy/*`).
  - `transactions.py` — paginated history, daily spend summary, and aggregate stats.
  - `health.py` / `metrics.py` — liveness, readiness, and Prometheus metrics.
- **Policy cache (`app/services/policy_cache.py`):** Short-TTL cache for fast local pre-checks, invalidated after on-chain spend submissions.
- **Soroban client (`app/services/soroban_client.py`):** Prepares, decodes, validates, and submits Soroban contract invocations.
- **Database (`app/models.py`):** Read-optimized mirror of payment attempts (`Transaction`) and raw contract events (`ContractEvent`).
- **Python SDK (`sdk/bridle_sdk/`):** Client wrapper that handles local verification and signing of authorization entries before submission.
