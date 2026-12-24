# x402 integration guide for API sellers

If you operate an HTTP API and want AI agents using Bridle to pay for
requests with Stellar assets, you implement standard **x402 v2** (Stellar
`exact` scheme). You do **not** install a Bridle SDK, call the Bridle relay,
or register with Bridle.

For protocol sources and the buyer-side flow, see
[docs/X402_DESIGN.md](X402_DESIGN.md). The reference demo server in this repo
is [examples/x402_demo/paid_api.py](../examples/x402_demo/paid_api.py).

---

## What a seller sees on the wire

From your API's perspective, a Bridle-gated agent looks like any standard
x402 v2 client. You never see the buyer's Bridle API key or any Bridle
headers.

### 1. First request (no payment header)

The agent sends a normal HTTP request (e.g. `GET /weather`) without a
`PAYMENT-SIGNATURE` header.

Respond with HTTP **`402 Payment Required`** and a **`PAYMENT-REQUIRED`**
header containing standard base64-encoded JSON:

```json
{
  "x402Version": 2,
  "resource": {
    "url": "http://localhost:9000/weather",
    "description": "Today's weather",
    "mimeType": "application/json"
  },
  "accepts": [
    {
      "scheme": "exact",
      "network": "stellar:testnet",
      "amount": "10000",
      "asset": "C...",
      "payTo": "G...",
      "maxTimeoutSeconds": 60,
      "extra": {
        "areFeesSponsored": true
      }
    }
  ]
}
```

Requirements for Bridle's `BridleClient.fetch()` to accept your offer:

- `x402Version` must be `2`.
- `scheme` must be `"exact"`.
- `network` must be a CAIP-2 Stellar network ID (`"stellar:testnet"` or
  `"stellar:pubnet"`).
- `amount` is a positive integer string in the token's smallest unit (e.g.
  `"10000"` = 0.001 USDC for a 7-decimal asset).
- `asset` is a SEP-41 token contract address (`C...`).
- `payTo` is the Stellar address receiving payment.
- `maxTimeoutSeconds` is a positive integer (Bridle caps the auth entry
  expiration to `ceil(maxTimeoutSeconds / 5)` ledgers).
- `extra.areFeesSponsored` must be `true`.

### 2. Retry request (with `PAYMENT-SIGNATURE`)

If Bridle's on-chain policy approves the spend, the agent retries the exact
same HTTP request with a **`PAYMENT-SIGNATURE`** header: base64-encoded JSON
containing the `PaymentPayload`:

```json
{
  "x402Version": 2,
  "resource": {
    "url": "http://localhost:9000/weather",
    "description": "Today's weather",
    "mimeType": "application/json"
  },
  "accepted": { "...the chosen requirement from accepts[]..." },
  "payload": {
    "transaction": "<base64 unsigned TransactionEnvelope XDR with signed transfer auth entry>"
  }
}
```

If Bridle's policy rejects the spend (for example, your `payTo` address is
not on the agent's allowlist or the daily cap is exceeded), the agent stops
and **never sends a retry**.

---

## How to verify and settle payment

Do not trust `PAYMENT-SIGNATURE` directly. Decode it and forward both the
decoded `paymentPayload` and your own server-side `paymentRequirements` to
your x402 facilitator (matching
[examples/x402_demo/paid_api.py](../examples/x402_demo/paid_api.py)):

1. **Decode the header:**
   `payload = json.loads(base64.b64decode(signature))`
2. **Build the facilitator request body:**
   ```json
   {
     "x402Version": 2,
     "paymentPayload": { "...decoded PAYMENT-SIGNATURE..." },
     "paymentRequirements": { "...your server-side requirement..." }
   }
   ```
   Always supply your own `paymentRequirements` from server config—never copy
   price, `asset`, or `payTo` blindly from the client's payload.
3. **Verify (`POST {FACILITATOR_URL}/verify`):**
   Check `verified.get("isValid")`. If false, return HTTP `402` with
   `PAYMENT-REQUIRED` and a base64-encoded `PAYMENT-RESPONSE` containing
   `{"success": false, "errorReason": "...", "network": "stellar:testnet"}`.
4. **Settle (`POST {FACILITATOR_URL}/settle`):**
   The facilitator wraps the agent's signed `transfer` authorization entry in
   its own fee-sponsored transaction and submits it to Stellar.
   - If `settled.get("success")` is false, return HTTP `402` with
     `PAYMENT-REQUIRED` and `PAYMENT-RESPONSE` (base64 of `settled`).
   - If true, serve the protected resource with HTTP `200` and a
     `PAYMENT-RESPONSE` header (base64 of `settled`, including `transaction`,
     `network`, and `payer`).

If your facilitator requires authentication (for example, an API key header),
attach it on the server-to-facilitator requests (see
`FACILITATOR_AUTH_HEADER` in the demo below).

---

## Running the demo server (`examples/x402_demo/paid_api.py`)

The demo server exposes a single paid endpoint, `GET /weather`, on
`stellar:testnet`.

### Environment variables

| Variable | Purpose |
|---|---|
| `DEMO_PAY_TO` | Stellar address (`G...` or `C...`) that receives payment |
| `DEMO_ASSET` | SEP-41 token contract address (`C...`, e.g. testnet USDC) |
| `DEMO_PRICE` | Price in smallest units (default `"10000"`) |
| `FACILITATOR_URL` | Base URL of your Stellar testnet x402 facilitator (no trailing slash) |
| `FACILITATOR_AUTH_HEADER` | Optional `"Header-Name: value"` sent to `/verify` and `/settle` |

### Start and test

```bash
cd examples/x402_demo
cp .env.example .env            # fill in the variables above
set -a; . ./.env; set +a
pip install -e ../../sdk uvicorn fastapi
uvicorn paid_api:app --port 9000
```

Inspect the unpaid `402` response:

```bash
curl -i http://localhost:9000/weather
```

You should see HTTP `402` with a `PAYMENT-REQUIRED` header. Then run
`python agent.py` (with `DEMO_PAY_TO` allowlisted in the buyer's Bridle
Contract) to complete a paid request and receive:

```json
{"city": "Lagos", "forecast": "sunny", "paid_tx": "<stellar-tx-hash>"}
```

along with the `PAYMENT-RESPONSE` header.

> **Demo limitations:** `examples/x402_demo/paid_api.py` is **testnet only**
> and is not a production paywall—it has no replay cache, no idempotency
> tracking, and no persistence.

---

## What Bridle does not do

- **Bridle does not verify or settle payments for the seller.** Your
  facilitator verifies the authorization entry, pays the network fee, and
  submits the Stellar transfer.
- **Bridle does not provide a seller SDK or seller-side API.** You only
  implement x402 v2. The only Bridle-side requirement is that the *buyer's*
  contract owner must add your `payTo` address to their allowlist.
- **Bridle does not make policy recording and settlement atomic.** Bridle
  records the spend on-chain before the agent signs the x402 payment. If
  your facilitator rejects or fails to settle the payment, you do not serve
  the resource, and the buyer's daily cap remains consumed.
- **Bridle does not provide replay protection or persistence on your API.**
  Track settled payments/nonces or rely on your facilitator's replay checks
  in production.
- **Bridle cannot stop a buyer from bypassing Bridle.** If code outside
  `BridleClient` holds the agent's key, it can pay your x402 endpoint
  directly; your seller flow only validates that the Stellar payment itself
  is valid.
- **Bridle does not support x402 v1 (`X-PAYMENT`) or non-sponsored fees
  (`areFeesSponsored: false`).**
