# x402 through Bridle: design

`BridleClient.fetch(url)` lets an agent call an API protected by x402 (HTTP
402 Payment Required) and pay it **only if Bridle's on-chain policy allows
the payment**. This document records what the x402 protocol requires (from
the sources linked below, read on 2026-12-04), how Bridle fits in, and the
limits of the guarantee.

Building a paid API that accepts x402 payments from Bridle agents? See the
seller guide in [docs/X402_SELLER.md](X402_SELLER.md).

## What x402 specifies (v2, Stellar "exact" scheme)

Sources:

- [x402 v2 specification](https://github.com/x402-foundation/x402/blob/main/specs/x402-specification-v2.md)
  (the repo moved from `coinbase/x402` to `x402-foundation/x402`)
- [HTTP transport, v2](https://github.com/x402-foundation/x402/blob/main/specs/transports-v2/http.md)
- [Exact scheme on Stellar](https://github.com/x402-foundation/x402/blob/main/specs/schemes/exact/scheme_exact_stellar.md)
- TypeScript reference client:
  [`mechanisms/stellar/src/exact/client/scheme.ts`](https://github.com/x402-foundation/x402/blob/main/typescript/packages/mechanisms/stellar/src/exact/client/scheme.ts),
  [`core/src/http/x402HTTPClient.ts`](https://github.com/x402-foundation/x402/blob/main/typescript/packages/core/src/http/x402HTTPClient.ts),
  [`core/src/client/x402Client.ts`](https://github.com/x402-foundation/x402/blob/main/typescript/packages/core/src/client/x402Client.ts)
- [Stellar docs: x402](https://developers.stellar.org/docs/build/agentic-payments/x402)
- [OpenZeppelin Relayer: Stellar x402 facilitator guide](https://docs.openzeppelin.com/relayer/1.4.x/guides/stellar-x402-facilitator-guide)

Facts this implementation relies on:

| Topic | What the sources say |
|---|---|
| Version | The Stellar scheme supports `x402Version` **2** only ("we don't plan to support v1"). |
| 402 response | Status 402 with a `PAYMENT-REQUIRED` header: standard base64 of a JSON `PaymentRequired`. The reference client reads the header; the body is only a fallback for v1. |
| `PaymentRequired` | `x402Version`, `resource` (`url`, `description`, `mimeType`, ...), `accepts[]`, optional `error`, `extensions`. |
| `accepts[]` item | `scheme`, `network` (CAIP-2: `stellar:testnet`, `stellar:pubnet`), `amount` (atomic units, string), `asset` (SEP-41 contract address), `payTo`, `maxTimeoutSeconds`, `extra`. Stellar's `extra.areFeesSponsored` is "currently always true"; the reference client refuses requirements without it. |
| Payment | The client retries with a `PAYMENT-SIGNATURE` header: base64 JSON `PaymentPayload` = `x402Version`, `resource`, `accepted` (the chosen requirement), `payload`. |
| Stellar `payload` | `{"transaction": "<base64 XDR>"}`: a transaction with one `invokeHostFunction` op calling `transfer(from, to, amount)` on the `asset` contract. The client signs the **authorization entries, not the transaction**; the reference client never signs the envelope, and the OpenZeppelin facilitator checks the envelope has no signatures. |
| Expiration | Auth entry expiration must not exceed `currentLedger + ceil(maxTimeoutSeconds / estimatedLedgerSeconds)`; 5 s is the reference fallback for the ledger time. |
| Settlement | The facilitator rebuilds the transaction with its own source account, pays the fee, submits it, and the server returns a `PAYMENT-RESPONSE` header (base64 JSON: `success`, `transaction`, `network`, `payer`). |
| Python | The official `x402` Python package has no Stellar mechanism (only cardano, evm, svm, tvm), so this is implemented from the spec. |
| Spending limits | The v2 spec calls budget management "out of scope" and "implementation-specific". The Python SDK has a per-payment USD cap for EVM-style default assets; nothing Stellar-specific. |

### Not verified (and how the code handles it)

- **Envelope vs bare transaction.** The reference returns
  `tx.built.toXdr()`. We could not read the JS SDK to confirm that this is a
  `TransactionEnvelope`; we send a `TransactionEnvelope` (unsigned), which is
  what the Python SDK produces and what an envelope-signature check implies.
- **Transaction source account.** The reference does not set one explicitly.
  It must not be the payer: with the payer as source, simulation returns
  *source-account* credentials that only the envelope signature satisfies,
  and the facilitator discards the envelope. Bridle uses a throwaway account
  with sequence 0, the same technique its relay already uses.
- **Credential type.** We sign whatever credential type simulation returns
  (`sorobanCredentialsAddress` or `...AddressV2`); the spec says facilitators
  must accept both.
- **Hosted facilitator URL layout and auth** (e.g. OpenZeppelin's
  `channels.openzeppelin.com/x402/testnet`, which needs an API key): the
  demo takes the base URL and an optional auth header from the environment
  and appends the spec's `/verify` and `/settle`. Confirm against your
  facilitator's documentation.

## How Bridle fits in

```
agent                 Bridle relay              Bridle contract        paid API     facilitator
  | GET /data  ------------------------------------------------------------->|
  |<-------------------------------------------------- 402 PAYMENT-REQUIRED --|
  | POST /relay/x402/prepare --->| local pre-check (allowlist, caps, kill switch)
  |<-- spend entry + payment tx -| (403 here = rejected, nothing signed)
  | verify both, sign spend entry only
  | POST /relay/x402/authorize ->| check_and_record_spend -->| records spend or rejects
  |<-- approved / 403 -----------|
  | (only if approved) sign the transfer auth entry
  | GET /data + PAYMENT-SIGNATURE ------------------------------------------>| /settle ->|
  |<---------------------------------------------------- 200 PAYMENT-RESPONSE|<----------|
  | POST /relay/x402/settlement ->| stores settlement_tx_hash on the log row
  |<-- 200 updated transaction ---|
```

1. **Parse and select.** Decode `PAYMENT-REQUIRED`; keep `accepts` entries
   with `scheme == "exact"`, the client's network (`stellar:testnet` or
   `stellar:pubnet`, from its passphrase), `extra.areFeesSponsored` true and a
   non-empty `asset`; take the first. Optionally refuse above `max_amount`.
   Anything malformed raises `X402Error` before anything is signed.
2. **Pre-check (the "preview").** `POST /relay/x402/prepare` runs the same
   local pre-check as `/relay/prepare` and, if it passes, returns two
   unsigned items: the `check_and_record_spend(agent, payTo, asset, amount)`
   entry, and the x402 payment transaction with its unsigned `transfer`
   entry, built and simulated by the relay (the agent never needs an RPC
   endpoint). Once Bridle Contract v0.2 ships `preview_spend`, this step
   will call it (B2).
3. **On-chain check (the real check).** The SDK verifies the spend entry
   (same verify-before-signing rules as `pay()`), signs it, and sends it to
   `POST /relay/x402/authorize`, which submits `check_and_record_spend`. The
   contract approves and records the spend, or rejects it. A rejection
   raises `BridleRejected` with the contract's reason, and **the x402
   payment is never signed**.
4. **Sign the x402 payment.** Only after approval does the SDK sign the
   `transfer` authorization entry. Before signing it checks the transaction
   has exactly one operation, a `transfer(agent, payTo, amount)` on `asset`
   with exactly one authorization entry, for this agent, without nested
   authorizations, and that the source account is not the agent. It sets
   the expiration to `min(relay's suggestion, current + ceil(maxTimeoutSeconds / 5))`.
5. **Pay.** Retry the original request once with `PAYMENT-SIGNATURE`. A
   second 402 raises `X402PaymentFailed`; the SDK never pays twice for one
   `fetch()`.
6. **Report settlement.** On a successful `PAYMENT-RESPONSE`, the SDK extracts
   the 64-hex `transaction` hash, exposes it as
   `result.payment.settlement_tx_hash`, and reports it to
   `POST /relay/x402/settlement` with the `transaction_id` from step 3. The
   relay validates the format and stores it on the approved transaction row
   (shown as `settlement_tx_hash` in `/transactions` responses). Reporting is
   best-effort: the payment already happened, so a relay failure does not
   change a successful `fetch()` result.

## Trust model: a gate and a record, not atomic enforcement

The x402 transfer settles through the resource server's facilitator, **not
through the Bridle contract**. So in this version:

- Bridle is a **gate**: an honest `BridleClient` does not sign an x402
  payment the contract rejected. But the agent's key is what authorizes the
  transfer. Code holding that key outside the SDK (or a modified SDK) can
  pay any x402 server directly, and nothing on-chain stops it. With
  `pay()`, the relay submits both calls; with `fetch()`, the contract never
  sees the transfer.
- Bridle is a **record**: every approved x402 payment is first recorded
  on-chain by `check_and_record_spend`, so daily caps and the dashboard
  account for it.
- The two are **not atomic**. If settlement fails after approval (the
  facilitator is down, the payment expires, the server refuses it), the
  spend stays recorded although no money moved. This errs on the safe side:
  the cap is consumed early, never exceeded. A `PAYMENT-RESPONSE` with
  `success: false` is reported to the caller.
- The amount, recipient and token are bound: the SDK only proceeds when the
  recorded spend and the signed `transfer` have the same `payTo`, `amount`
  and `asset`, both taken from the 402 the server sent.

**Stronger option (future work).** Make the agent's account an OpenZeppelin
Stellar smart account whose policy calls Bridle's check inside
`__check_auth`. Then every `transfer` the agent authorizes, through x402 or
anything else, is checked atomically by the chain, and the SDK gate becomes
a convenience. Bridle-Contract has a design for this,
[docs/OZ_POLICY_DESIGN.md](https://github.com/Bridle-Stellar/Bridle-Contract/blob/main/docs/OZ_POLICY_DESIGN.md),
marked "design only, not implemented": it found real gaps in the mapping,
and it needs agent accounts that are contracts rather than plain keypairs.

## Not covered yet

- x402 v1 (`X-PAYMENT`), which the Stellar scheme does not support anyway.
- Non-sponsored fees (`areFeesSponsored: false`), which the spec says do not
  exist yet.
- `preview_spend` (needs Bridle Contract v0.2).

## Sequence Diagram (`BridleClient.fetch`)

The diagram below shows how `BridleClient.fetch()` coordinates the Bridle gate (`/relay/x402/prepare` and `/relay/x402/authorize`) with the paid API's x402 v2 flow. Enforcement is **not atomic** with settlement: the spend is recorded on-chain during `/relay/x402/authorize`, before the paid API's facilitator settles the transfer.

```mermaid
sequenceDiagram
    actor SDK as BridleClient.fetch
    participant PaidAPI as Paid API (x402 v2)
    participant Relay as Bridle Backend (/relay/x402)
    participant Chain as Soroban Contract

    SDK->>PaidAPI: GET resource
    PaidAPI-->>SDK: 402 Payment Required (PAYMENT-REQUIRED header)
    SDK->>SDK: Parse & select payable requirement (exact, sponsored fees, contract asset)

    rect rgb(235, 245, 255)
        Note over SDK,Chain: Bridle gate & record (on-chain, before settlement)
        SDK->>Relay: POST /relay/x402/prepare
        Relay->>Chain: Prepare check_and_record_spend + unsigned x402 transfer tx
        Relay-->>SDK: 200 OK (unsigned spend auth entry + unsigned payment tx)
        SDK->>SDK: Verify & sign spend auth entry
        SDK->>Relay: POST /relay/x402/authorize (signed spend auth entry)
        Relay->>Chain: Submit check_and_record_spend
        alt Policy denied
            Relay-->>SDK: 403 Forbidden (BridleRejected)
        else Policy approved & recorded on-chain
            Relay-->>SDK: 200 OK (transaction_id, contract_tx_hash)
        end
    end

    Note over SDK,PaidAPI: Non-atomic boundary: spend is already recorded on-chain
    SDK->>SDK: Verify & sign payment transaction auth entry
    SDK->>PaidAPI: Retry GET resource (PAYMENT-SIGNATURE header)
    PaidAPI-->>SDK: 200 OK + PAYMENT-RESPONSE (or 402 / settlement failure -> X402PaymentFailed)
    SDK->>Relay: POST /relay/x402/settlement (transaction_id, settlement_tx_hash)
    Relay-->>SDK: 200 OK (updated transaction row)
```
