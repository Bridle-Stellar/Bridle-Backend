# Your First 10 Minutes with Bridle Backend

A quickstart tutorial covering the backend API and the Python SDK.

## 1. Run the API locally

```bash
cp .env.example .env
# Edit .env with your BRIDLE_CONTRACT_ID, SOROBAN_RPC_URL, NETWORK_PASSPHRASE, and API key
pip install -r requirements.txt
uvicorn app.main:app --reload
```

Verify the server is up:

```bash
curl -s http://localhost:8000/health
# {"status": "ok"}

curl -s http://localhost:8000/ready
# {"status": "ready", "checks": {...}}
```

## Replay a ledger range

After an outage, replay contract events into the local transaction log with
an inclusive ledger range. The command is safe to rerun: spend transactions
are deduplicated by contract transaction hash, and raw contract events are
deduplicated by their ledger, type, topics, and payload.

```bash
python -m app.backfill --from 1000 --to 1200 --dry-run
python -m app.backfill --from 1000 --to 1200
```

The dry run fetches and counts matching events without initializing or writing
the database. The command uses the configured `SOROBAN_RPC_URL`,
`BRIDLE_CONTRACT_ID`, and `DATABASE_URL`.

## 2. Inspect the current on-chain policy

```bash
curl -s -H "X-API-Key: $API_KEY" http://localhost:8000/policy
```

You will see the `owner`, registered `agents`, `token`, `daily_cap`, `per_call_max`, `kill_switch_active`, `allowlist`, and today's spend (`spent_today`, `remaining_today`).

## 3. Make a guarded payment with the Python SDK

```bash
pip install ./sdk
```

```python
from bridle_sdk import BridleClient
from bridle_sdk.exceptions import BridleRejected
from stellar_sdk import Keypair

agent = Keypair.from_secret("S...")  # Agent secret key (signs auth entries only)

client = BridleClient(
    base_url="http://localhost:8000",
    api_key="your-api-key",
    agent=agent,
)

try:
    result = client.pay(
        destination="G...",
        amount=1_000_000,  # smallest token unit
        token="USDC",
    )
    print("Approved:", result.transaction_id, result.payment_tx_hash)
except BridleRejected as exc:
    print(f"Rejected ({exc.reason}): {exc.message}")
```

Under the hood, `client.pay(...)` calls `POST /relay/prepare`, verifies the returned authorization entries match your request, signs both entries locally with `agent`, and submits them to `POST /relay/submit`.

## 4. Check the transaction log

```bash
curl -s -H "X-API-Key: $API_KEY" "http://localhost:8000/transactions?limit=5"
```

Every payment attempt—approved or rejected—is recorded with its status, optional `rejection_reason`, and on-chain transaction hashes.
