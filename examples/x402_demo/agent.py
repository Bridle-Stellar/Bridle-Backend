"""
An agent paying the demo API through Bridle. TESTNET ONLY.

    python agent.py                  (from this directory, after the README's setup)

It calls BridleClient.fetch(): on the API's 402, Bridle checks the payment
against the agent's on-chain policy first. If the policy rejects it (try
removing DEMO_PAY_TO from the allowlist, or lowering the daily cap), the
script prints the rejection and nothing is paid.
"""

from __future__ import annotations

import os
import sys

from bridle_sdk import BridleClient, BridleRejected, X402Error, X402PaymentFailed

TESTNET = "Test SDF Network ; September 2015"

client = BridleClient(
    relay_url=os.environ.get("BRIDLE_RELAY_URL", "http://127.0.0.1:8000"),
    agent_secret_key=os.environ["AGENT_SECRET_KEY"],
    api_key=os.environ["BRIDLE_API_KEY"],
    contract_id=os.environ["BRIDLE_CONTRACT_ID"],
    network_passphrase=TESTNET,
    timeout=60,
)

url = os.environ.get("DEMO_API_URL", "http://127.0.0.1:9000/weather")
try:
    result = client.fetch(url, max_amount=int(os.environ.get("DEMO_MAX_AMOUNT", "100000")))
except BridleRejected as e:
    print(f"Bridle blocked the payment: {e.reason}: {e.message}")
    sys.exit(1)
except X402PaymentFailed as e:
    print(f"Paid API refused the payment: {e} (settlement: {e.settlement})")
    sys.exit(2)
except X402Error as e:
    print(f"Could not use the API's 402: {e}")
    sys.exit(3)

print("HTTP", result.response.status_code, result.response.json())
if result.payment:
    p = result.payment
    print(f"Paid {p.requirement['amount']} to {p.requirement['payTo']}")
    print(f"  Bridle record: transaction {p.transaction_id}, check_and_record_spend tx {p.contract_tx_hash}")
    print(f"  Settlement:    {p.settlement}")
    print(f"  Remaining today: {p.remaining_today}")
