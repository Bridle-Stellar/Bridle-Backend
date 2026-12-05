# x402 demo: an agent paying an API through Bridle (testnet only)

Two scripts:

- `paid_api.py`: a tiny API whose `GET /weather` costs 0.001 USDC per call,
  using x402 v2 (the Stellar `exact` scheme). It verifies and settles through
  an x402 facilitator.
- `agent.py`: an agent that calls the API with `BridleClient.fetch()`. Bridle
  checks the payment against the agent's on-chain policy **before** the
  agent signs anything. See [docs/X402_DESIGN.md](../../docs/X402_DESIGN.md)
  for the flow and for what Bridle does and does not guarantee here.

**Testnet only.** Never put a mainnet key in these files.

## What you need

1. A Bridle Contract deployed on testnet, with the agent registered and the
   API's `DEMO_PAY_TO` address on its allowlist (see Bridle-Contract's README).
2. This backend running against that contract (README, "Quick start"), with
   an API key: `python -m app.security new-key`.
3. The agent account funded with testnet XLM (Friendbot) and holding testnet
   USDC, with a USDC trustline.
4. An x402 facilitator for `stellar:testnet`. The Stellar docs list
   OpenZeppelin's hosted one, which needs an API key. Put its base URL in
   `FACILITATOR_URL` and the key in `FACILITATOR_AUTH_HEADER`, following
   your facilitator's documentation (we could not verify the exact header
   format; see the design doc's "Not verified" list).

## Run

```bash
cd examples/x402_demo
cp .env.example .env            # fill it in
set -a; . ./.env; set +a        # load it into the shell
pip install -e ../../sdk uvicorn fastapi
uvicorn paid_api:app --port 9000 &
python agent.py
```

Without a payment the API answers 402, which you can see with
`curl -i localhost:9000/weather`: the `PAYMENT-REQUIRED` header holds the
base64 requirements. `agent.py` should then print the weather, the Bridle
transaction ID, the `check_and_record_spend` transaction hash, and the
facilitator's settlement result.

To see Bridle say no, remove `DEMO_PAY_TO` from the allowlist (or set a daily
cap below the price) and run `agent.py` again. It prints the contract's
rejection reason, and no payment is signed.

## Status

The 402 path (the API answering with valid `PAYMENT-REQUIRED`, and the SDK
parsing it and refusing what it cannot pay) has been run locally. The full
testnet run, with a facilitator, has not been run by the maintainers yet,
because it needs a facilitator API key. If you run it, please open an issue
with the output (redact your keys).
