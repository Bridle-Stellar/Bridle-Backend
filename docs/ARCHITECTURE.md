# Architecture

## Relay Spend Flow

The payment relay in [`app/routers/relay.py`](../app/routers/relay.py) splits every guarded payment into two calls (`POST /relay/prepare` and `POST /relay/submit`) so the agent always signs its own Soroban authorization entries for both `check_and_record_spend` and the SEP-41 `transfer`.

```mermaid
sequenceDiagram
    actor Client as Agent / SDK
    participant API as Bridle Backend (relay.py)
    participant DB as Database
    participant RPC as Soroban RPC

    Client->>API: POST /relay/prepare (agent, destination, token, amount)
    API->>API: Parse amount, resolve token contract ID
    API->>API: Local policy pre-check (policy cache)
    alt Pre-check rejected
        API->>DB: Log Transaction (status=rejected, reason=...)
        API-->>Client: 403 Forbidden (RelayPaymentResponse with rejection)
    else Pre-check approved
        API->>RPC: prepare_check_and_record_spend(...)
        API->>RPC: prepare_transfer(...)
        alt SorobanCallError
            API-->>Client: 502 Bad Gateway
        else Prepared
            API-->>Client: 200 OK (unsigned spend + transfer auth entry XDRs)
        end
    end

    Note over Client: Agent verifies entries and signs both auth entries

    Client->>API: POST /relay/submit (signed spend + transfer auth entry XDRs)
    API->>API: Decode & validate spend/transfer invocations against payload
    alt Invalid amount / XDR / mismatch
        API-->>Client: 400 Bad Request
    end
    API->>API: Local policy pre-check (policy cache)
    alt Pre-check rejected
        API->>DB: Log Transaction (status=rejected, reason=...)
        API-->>Client: 403 Forbidden (RelayPaymentResponse with rejection)
    end

    API->>RPC: submit_check_and_record_spend(spend_auth_entry_xdr)
    alt SorobanCallError (RPC unreachable)
        API->>DB: Log Transaction (status=rejected, reason=upstream_error)
        API-->>Client: 403 Forbidden (rejection.reason=upstream_error)
    else Authorization denied on-chain
        API->>API: Invalidate policy cache
        API->>DB: Log Transaction (status=rejected, reason=chain_authorization_denied, contract_tx_hash)
        API-->>Client: 403 Forbidden (rejection.reason=chain_authorization_denied)
    else Authorized on-chain
        API->>API: Invalidate policy cache
        API->>RPC: submit_transfer(transfer_auth_entry_xdr)
        alt Transfer delivery failed (SorobanCallError)
            API->>DB: Log Transaction (status=approved, detail="Authorized on-chain ... delivery failed", contract_tx_hash)
            API-->>Client: 502 Bad Gateway (transaction_id, message)
        else Transfer submitted
            API->>DB: Log Transaction (status=approved, contract_tx_hash, payment_tx_hash)
            API-->>Client: 200 OK (RelayPaymentResponse: approved, tx hashes, spend totals)
        end
    end
```
