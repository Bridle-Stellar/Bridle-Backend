# Glossary

| Term | Definition |
| --- | --- |
| **Agent** | A Stellar account (`G...`) registered in the Bridle policy contract that signs its own Soroban authorization entries for payments. |
| **Allowlist** | The list of approved destination addresses (with categories) permitted to receive payments under the on-chain policy. |
| **Daily cap** | Maximum total amount (in the token's smallest unit) an agent may spend within the current UTC day. |
| **Facilitator** | In x402, the third-party or API-operated service that sponsors fees and settles the signed SEP-41 transfer transaction. |
| **Kill switch** | An emergency on-chain boolean flag controlled by the policy owner that immediately rejects all payment attempts when active. |
| **Per-call max** | Maximum amount permitted for a single payment invocation. |
| **Relayer** | The Bridle Backend service that prepares unsigned authorization entries, checks policy, submits `check_and_record_spend`, and (for standard relay flows) submits the SEP-41 transfer. It never holds the agent's or owner's signing key. |
| **SAC** | **Stellar Asset Contract** — a built-in Soroban smart contract wrapping a classic Stellar asset so it exposes the SEP-41 token interface. |
| **SEP-41** | Stellar's standard token interface on Soroban (`transfer`, `balance`, etc.). |
| **Soroban** | Stellar's smart contract platform where the Bridle policy contract runs. |
| **Stroop** | The smallest unit of XLM (`1 XLM = 10,000,000 stroops`). Other SEP-41 tokens define their own decimal precision. |
| **x402** | An HTTP 402 Payment Required protocol where a server replies with a `PAYMENT-REQUIRED` header and the client retries with a signed `PAYMENT-SIGNATURE` header. |
| **XDR** | **External Data Representation** — the compact binary format (base64-encoded in JSON APIs) used by Stellar and Soroban for transactions and authorization entries. |
