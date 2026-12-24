# ADR-0003: Gate-and-Record for x402 Instead of Atomic Enforcement

- **Status:** Accepted
- **Date:** 2026-12-20
- **Related:** [X402_DESIGN](../X402_DESIGN.md)

## Context
`BridleClient.fetch()` coordinates an HTTP request to a paid x402 v2 API with on-chain policy enforcement on Stellar. Callers may expect atomic execution where either the policy check records spend and the transfer settles, or neither happens.

## Decision
Use a **gate-and-record** model rather than claiming atomic enforcement (see [X402_DESIGN](../X402_DESIGN.md)). Through `/relay/x402/prepare` and `/relay/x402/authorize`, the backend runs `check_and_record_spend` on Soroban before the SDK signs the x402 `transfer` authorization entry. The paid API's **facilitator**—not the Bridle contract—settles that transfer.

## Why True Atomicity Is Not Possible Today
- **Separate settlement path:** HTTP delivery, the Bridle contract call, and the facilitator's Stellar transaction do not share a single atomic commit.
- **Mid-flight failures:** If settlement fails after `/relay/x402/authorize` succeeds (facilitator down, expired entry, or refused payment), the spend remains recorded on-chain.
- **Client-side signing:** Because the agent's key authorizes the transfer, code holding that key outside the SDK can pay an x402 API directly without calling Bridle.

## Consequences & Trade-offs
- **Honest guarantees:** The SDK binds `payTo`, `amount`, and `asset` between the recorded spend and the signed `transfer`, and never signs a rejected payment.
- **Conservative cap accounting:** Failed settlements after approval consume the daily cap early rather than exceeding it; `PAYMENT-RESPONSE` failures are surfaced to callers.
- **Simpler operations:** Avoids smart-account migrations today; stronger atomic enforcement via `__check_auth` remains future work (see [X402_DESIGN](../X402_DESIGN.md)).
