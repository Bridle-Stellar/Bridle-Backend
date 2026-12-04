# bridle-sdk

Minimal Python client for routing an AI agent's payments through a
Bridle relay so they're checked against on-chain spending guardrails.

## Install

From the repo root (editable, for local development against this backend):

```bash
pip install -e sdk/
```

Requires Python 3.10+ and `stellar-sdk` 15.0.0+ (the first release that
decodes the `SOROBAN_CREDENTIALS_ADDRESS_V2` authorization entries the relay
returns). CI tests the SDK on its own, without the server's dependencies, on
Python 3.10 through 3.13. Not yet published to PyPI.

## Usage

```python
from bridle_sdk import BridleClient, BridleRejected

client = BridleClient(relay_url="https://your-bridle-instance", agent_secret_key="S...", api_key="brdl_...")

try:
    result = client.pay(destination="GDESTINATION...", amount="1000000", token="native")
    print("paid:", result.payment_tx_hash)
except BridleRejected as e:
    print("blocked:", e.reason, e.message)  # e.g. "daily_cap_exceeded"
```

An `async def` agent loop can use `await client.pay_async(...)` instead.

### The relay doesn't get to choose what you sign

Before signing, the SDK decodes both authorization entries the relay
returned and checks they authorize exactly what you asked for: a
SEP-41 `transfer` of `amount` to `destination` on the requested token, and
the matching `check_and_record_spend`, signed by this agent, with no
nested authorizations. Anything else raises `BridleVerificationError`
and nothing is signed or sent.

Pin the contract and network too, so a dishonest relay can't route the
policy check to a different contract:

```python
client = BridleClient(
    relay_url="https://your-bridle-instance",
    agent_secret_key="S...",
    contract_id="C...",  # your Bridle Contract instance
    network_passphrase="Test SDF Network ; September 2015",
)
```

`agent_secret_key` is the Stellar secret key for the agent identity
registered with Bridle Contract (via its owner-run `add_agent`) — **not**
Bridle Backend's own relayer key. Bridle Contract requires the agent
itself to authorize every spend, so `client.pay(...)` signs two Soroban
authorization entries locally with this key before sending anything to
the relay; the key itself is never transmitted. See the backend README's
"Auth model" section if you want the full why.

Point your existing payment call at `BridleClient.pay()` instead of
calling the destination directly, and handle `BridleRejected` the way
you'd handle any other payment decline.

## Paying x402 APIs

`client.fetch(url)` (or `await client.fetch_async(url)`) calls an API. If
the API answers HTTP 402 with x402 v2 payment requirements for Stellar,
the payment goes through Bridle's on-chain check first and is signed only
if the contract approves it:

```python
from bridle_sdk import BridleRejected, X402PaymentFailed

try:
    result = client.fetch("https://api.example.com/data", max_amount=100000)
except BridleRejected as e:  # the policy said no; nothing was signed
    print(e.reason)
except X402PaymentFailed as e:  # paid, but the API refused; the spend stays recorded
    print(e.settlement)
print(result.response.status_code, result.payment)
```

The API key goes only to the relay, never to the paid API. Bridle gates
and records x402 payments but does not settle them, so it cannot stop
other code holding the agent's key from paying directly. The backend's
`docs/X402_DESIGN.md` covers the protocol sources and trust model.
