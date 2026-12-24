# bridle-sdk Cookbook

Ten short, self-contained recipes for common agent payment tasks with
`bridle-sdk`.

All snippets read secrets and deployment IDs from environment variables (or
generate a throwaway `Keypair.random()` for dry runs)—never hardcode real
secret keys in source code.

```bash
export BRIDLE_RELAY_URL="http://localhost:8000"
export BRIDLE_API_KEY="brdl_example_replace_me"
export BRIDLE_CONTRACT_ID="C..."
export BRIDLE_NETWORK_PASSPHRASE="Test SDF Network ; September 2015"
export BRIDLE_AGENT_SECRET_KEY="S..."
export BRIDLE_DESTINATION="G..."
```

---

## 1. Make a basic payment with pinned contract and network

Pinning `contract_id` and `network_passphrase` ensures the SDK refuses to sign
entries if the relay points at an unexpected contract or network.

```python
import os

from stellar_sdk import Keypair

from bridle_sdk import (
    BridleAuthError,
    BridleClient,
    BridleRateLimited,
    BridleRejected,
    BridleUpstreamError,
    BridleVerificationError,
)

client = BridleClient(
    relay_url=os.environ.get("BRIDLE_RELAY_URL", "http://localhost:8000"),
    agent_secret_key=os.environ.get("BRIDLE_AGENT_SECRET_KEY") or Keypair.random().secret,
    api_key=os.environ.get("BRIDLE_API_KEY", "brdl_example_replace_me"),
    contract_id=os.environ.get("BRIDLE_CONTRACT_ID"),
    network_passphrase=os.environ.get("BRIDLE_NETWORK_PASSPHRASE", "Test SDF Network ; September 2015"),
)

destination = os.environ.get("BRIDLE_DESTINATION") or Keypair.random().public_key

try:
    result = client.pay(destination=destination, amount=1_000_000, token="native", resource="compute-job-42")
    print(f"Paid! tx={result.payment_tx_hash} remaining_today={result.remaining_today}")
except BridleRejected as exc:
    print(f"Policy rejected ({exc.reason}): {exc.message} [tx_id={exc.transaction_id}]")
except BridleAuthError as exc:
    print(f"Invalid or missing relay API key: {exc}")
except BridleRateLimited as exc:
    print(f"Rate limited; retry after {exc.retry_after}s")
except BridleVerificationError as exc:
    print(f"SECURITY ALERT — refused to sign mismatched entry: {exc}")
except BridleUpstreamError as exc:
    print(f"Relay or RPC error: {exc}")
```

---

## 2. Branch on specific policy rejection reasons

`BridleRejected.reason` is a stable machine-readable code so an agent can
decide whether to split a payment, pause, or escalate to a human.

```python
import os

from stellar_sdk import Keypair

from bridle_sdk import BridleClient, BridleRejected, BridleUpstreamError

client = BridleClient(
    relay_url=os.environ.get("BRIDLE_RELAY_URL", "http://localhost:8000"),
    agent_secret_key=os.environ.get("BRIDLE_AGENT_SECRET_KEY") or Keypair.random().secret,
    api_key=os.environ.get("BRIDLE_API_KEY", "brdl_example_replace_me"),
)

destination = os.environ.get("BRIDLE_DESTINATION") or Keypair.random().public_key

try:
    result = client.pay(destination=destination, amount=5_000_000, token="native")
    print("Approved:", result.payment_tx_hash)
except BridleRejected as exc:
    if exc.reason == "kill_switch_active":
        print("Emergency stop is active — halting all spending.")
    elif exc.reason == "daily_cap_exceeded":
        print("Daily budget exhausted — wait until next UTC day.")
    elif exc.reason == "per_call_max_exceeded":
        print("Single-call limit exceeded — request a smaller batch.")
    elif exc.reason == "destination_not_allowlisted":
        print("Destination not approved — ask owner to allowlist it.")
    elif exc.reason == "chain_authorization_denied":
        print("Agent key not registered or authorization failed on-chain.")
    else:
        print(f"Rejected ({exc.reason}): {exc.message}")
except BridleUpstreamError as exc:
    print(f"Could not reach relay: {exc}")
```

---

## 3. Check on-chain policy before paying

Read `GET /policy?fresh=true` to inspect the live kill switch, allowlist, and
remaining daily budget before starting an expensive workflow.

```python
import os

import httpx
from stellar_sdk import Keypair

from bridle_sdk import BridleClient, BridleRejected, BridleUpstreamError

relay_url = os.environ.get("BRIDLE_RELAY_URL", "http://localhost:8000").rstrip("/")
destination = os.environ.get("BRIDLE_DESTINATION") or Keypair.random().public_key
amount = 1_000_000

try:
    resp = httpx.get(f"{relay_url}/policy", params={"fresh": "true"}, timeout=8.0)
    resp.raise_for_status()
    policy = resp.json()
except httpx.HTTPError as exc:
    raise SystemExit(f"Policy unavailable: {exc}") from exc

allowed = {entry["destination"] for entry in policy["allowlist"]}
if policy["kill_switch_active"]:
    print("Skipping: kill switch is active.")
elif destination not in allowed:
    print(f"Skipping: {destination} is not on the allowlist.")
elif amount > policy["per_call_max"] or amount > policy["remaining_today"]:
    print(f"Skipping: amount {amount} exceeds per-call max or remaining budget ({policy['remaining_today']}).")
else:
    client = BridleClient(
        relay_url=relay_url,
        agent_secret_key=os.environ.get("BRIDLE_AGENT_SECRET_KEY") or Keypair.random().secret,
        api_key=os.environ.get("BRIDLE_API_KEY", "brdl_example_replace_me"),
    )
    try:
        result = client.pay(destination=destination, amount=amount, token="native")
        print("Paid:", result.payment_tx_hash)
    except (BridleRejected, BridleUpstreamError) as exc:
        print("Payment failed:", exc)
```

---

## 4. Pay inside an async agent loop (`pay_async`)

Use `pay_async()` in `asyncio` services so payment round trips do not block
the event loop.

```python
import asyncio
import os

from stellar_sdk import Keypair

from bridle_sdk import BridleClient, BridleRejected, BridleUpstreamError


async def pay_for_job(destination: str, amount: int) -> None:
    client = BridleClient(
        relay_url=os.environ.get("BRIDLE_RELAY_URL", "http://localhost:8000"),
        agent_secret_key=os.environ.get("BRIDLE_AGENT_SECRET_KEY") or Keypair.random().secret,
        api_key=os.environ.get("BRIDLE_API_KEY", "brdl_example_replace_me"),
        timeout=15.0,
    )
    try:
        result = await client.pay_async(destination=destination, amount=amount, token="native")
        print(f"Approved: payment_tx={result.payment_tx_hash} contract_tx={result.contract_tx_hash}")
    except BridleRejected as exc:
        print(f"Denied by policy ({exc.reason}): {exc.message}")
    except BridleUpstreamError as exc:
        print(f"Upstream error: {exc}")


asyncio.run(pay_for_job(os.environ.get("BRIDLE_DESTINATION") or Keypair.random().public_key, 500_000))
```

---

## 5. Handle rate limits (`BridleRateLimited`) safely

On HTTP 429 nothing was signed or submitted, so waiting `retry_after` seconds
and retrying is safe against double-spending.

```python
import os
import time

from stellar_sdk import Keypair

from bridle_sdk import BridleClient, BridleRateLimited, BridleRejected, BridleUpstreamError

client = BridleClient(
    relay_url=os.environ.get("BRIDLE_RELAY_URL", "http://localhost:8000"),
    agent_secret_key=os.environ.get("BRIDLE_AGENT_SECRET_KEY") or Keypair.random().secret,
    api_key=os.environ.get("BRIDLE_API_KEY", "brdl_example_replace_me"),
)

destination = os.environ.get("BRIDLE_DESTINATION") or Keypair.random().public_key

for attempt in range(1, 4):
    try:
        result = client.pay(destination=destination, amount=100_000, token="native")
        print("Paid:", result.payment_tx_hash)
        break
    except BridleRateLimited as exc:
        wait = min(exc.retry_after or 5.0, 30.0)
        print(f"Attempt {attempt} rate-limited; sleeping {wait}s...")
        time.sleep(wait)
    except BridleRejected as exc:
        print(f"Rejected ({exc.reason}): {exc.message}")
        break
    except BridleUpstreamError as exc:
        print(f"Relay error: {exc}")
        break
```

---

## 6. Abort immediately on `BridleVerificationError`

If a compromised or misconfigured relay returns an authorization entry for a
different destination, amount, token, contract, or network, the SDK raises
`BridleVerificationError` before signing. Never retry blindly.

```python
import os

from stellar_sdk import Keypair

from bridle_sdk import BridleClient, BridleRejected, BridleUpstreamError, BridleVerificationError

client = BridleClient(
    relay_url=os.environ.get("BRIDLE_RELAY_URL", "http://localhost:8000"),
    agent_secret_key=os.environ.get("BRIDLE_AGENT_SECRET_KEY") or Keypair.random().secret,
    api_key=os.environ.get("BRIDLE_API_KEY", "brdl_example_replace_me"),
    contract_id=os.environ.get("BRIDLE_CONTRACT_ID", "CAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAABSC4"),
    network_passphrase="Test SDF Network ; September 2015",
)

destination = os.environ.get("BRIDLE_DESTINATION") or Keypair.random().public_key

try:
    result = client.pay(destination=destination, amount=250_000, token="native")
    print("Verified and paid:", result.payment_tx_hash)
except BridleVerificationError as exc:
    # Nothing was signed or sent. Alert an operator and inspect the relay.
    print(f"ABORT: relay verification failed (nothing signed): {exc}")
except (BridleRejected, BridleUpstreamError) as exc:
    print(f"Payment did not complete: {exc}")
```

---

## 7. Pay an x402 API with a per-call `max_amount` guard

`fetch()` checks `max_amount` locally before even contacting Bridle, then runs
Bridle's on-chain check before signing the x402 payment.

```python
import os

from stellar_sdk import Keypair

from bridle_sdk import (
    BridleClient,
    BridleRejected,
    BridleUpstreamError,
    X402Error,
    X402PaymentFailed,
)

client = BridleClient(
    relay_url=os.environ.get("BRIDLE_RELAY_URL", "http://localhost:8000"),
    agent_secret_key=os.environ.get("BRIDLE_AGENT_SECRET_KEY") or Keypair.random().secret,
    api_key=os.environ.get("BRIDLE_API_KEY", "brdl_example_replace_me"),
    contract_id=os.environ.get("BRIDLE_CONTRACT_ID"),
    network_passphrase="Test SDF Network ; September 2015",
)

paid_url = os.environ.get("PAID_API_URL", "http://localhost:9000/weather")

try:
    result = client.fetch(paid_url, max_amount=50_000)
    print("HTTP:", result.response.status_code, result.response.text)
    if result.payment:
        print("Bridle contract tx:", result.payment.contract_tx_hash)
        print("Settlement:", result.payment.settlement)
except X402Error as exc:
    print(f"Unpayable or overpriced 402 response (nothing signed): {exc}")
except BridleRejected as exc:
    print(f"Bridle policy denied payment ({exc.reason}): {exc.message}")
except X402PaymentFailed as exc:
    print(f"API rejected payment after Bridle approval (tx_id={exc.transaction_id}): {exc.settlement}")
except BridleUpstreamError as exc:
    print(f"Relay error: {exc}")
```

---

## 8. Send an async POST request to an x402 API (`fetch_async`)

`fetch_async()` forwards HTTP method, headers, and JSON body on both the
initial probe and the paid retry, while keeping your Bridle API key private to
the relay.

```python
import asyncio
import os

from stellar_sdk import Keypair

from bridle_sdk import (
    BridleClient,
    BridleRejected,
    BridleUpstreamError,
    X402Error,
    X402PaymentFailed,
)


async def call_paid_inference() -> None:
    client = BridleClient(
        relay_url=os.environ.get("BRIDLE_RELAY_URL", "http://localhost:8000"),
        agent_secret_key=os.environ.get("BRIDLE_AGENT_SECRET_KEY") or Keypair.random().secret,
        api_key=os.environ.get("BRIDLE_API_KEY", "brdl_example_replace_me"),
        network_passphrase="Test SDF Network ; September 2015",
    )
    url = os.environ.get("PAID_API_URL", "http://localhost:9000/inference")
    try:
        result = await client.fetch_async(
            url,
            method="POST",
            headers={"Accept": "application/json"},
            json={"prompt": "Summarize today's Stellar testnet metrics."},
            max_amount=100_000,
        )
        print("Status:", result.response.status_code)
        if result.payment:
            print("Remaining today:", result.payment.remaining_today)
    except (X402Error, BridleRejected, X402PaymentFailed, BridleUpstreamError) as exc:
        print("Paid request failed:", exc)


asyncio.run(call_paid_inference())
```

---

## 9. Read recent transactions and daily spend summary

Query `/transactions` and `/transactions/summary` with your `X-API-Key` to
audit recent approvals and rejections.

```python
import os

import httpx

relay_url = os.environ.get("BRIDLE_RELAY_URL", "http://localhost:8000").rstrip("/")
api_key = os.environ.get("BRIDLE_API_KEY", "brdl_example_replace_me")
headers = {"X-API-Key": api_key}

try:
    with httpx.Client(base_url=relay_url, headers=headers, timeout=8.0) as http:
        summary = http.get("/transactions/summary")
        summary.raise_for_status()
        print("Summary:", summary.json())

        rejected = http.get("/transactions", params={"status": "rejected", "limit": 5})
        rejected.raise_for_status()
        for row in rejected.json().get("items", []):
            print(row["id"], row["destination"], row.get("rejection_reason"))
except httpx.HTTPStatusError as exc:
    print(f"HTTP {exc.response.status_code}: {exc.response.text}")
except httpx.HTTPError as exc:
    print(f"Network error: {exc}")
```

---

## 10. Wire Bridle tools into LangChain or CrewAI

Start with `payments=False` for read-only policy inspection, then enable
payments once your allowlist and caps are configured.

```python
import os

from stellar_sdk import Keypair

from bridle_sdk import BridleClient

client = BridleClient(
    relay_url=os.environ.get("BRIDLE_RELAY_URL", "http://localhost:8000"),
    agent_secret_key=os.environ.get("BRIDLE_AGENT_SECRET_KEY") or Keypair.random().secret,
    api_key=os.environ.get("BRIDLE_API_KEY", "brdl_example_replace_me"),
    contract_id=os.environ.get("BRIDLE_CONTRACT_ID"),
    network_passphrase="Test SDF Network ; September 2015",
)

try:
    from bridle_sdk.integrations.langchain import bridle_tools

    read_only_tools = bridle_tools(client, payments=False)
    full_tools = bridle_tools(client, payments=True)
    print("Read-only tools:", [t.name for t in read_only_tools])
    print("All tools:", [t.name for t in full_tools])
except ImportError as exc:
    print(f'Install the extra first: pip install "bridle-sdk[langchain]" ({exc})')
```
