"""
A LangChain agent that pays through Bridle. TESTNET ONLY.

    pip install "bridle-sdk[langchain]" langchain langchain-anthropic
    python langchain_agent.py

Environment: see README.md next to this file.
"""

from __future__ import annotations

import os

from langchain.agents import create_agent

from bridle_sdk import BridleClient
from bridle_sdk.integrations.langchain import bridle_tools

client = BridleClient(
    relay_url=os.environ.get("BRIDLE_RELAY_URL", "http://127.0.0.1:8000"),
    agent_secret_key=os.environ["BRIDLE_AGENT_SECRET_KEY"],
    api_key=os.environ["BRIDLE_API_KEY"],
    contract_id=os.environ["BRIDLE_CONTRACT_ID"],
    network_passphrase="Test SDF Network ; September 2015",
    timeout=60,
)
payments = os.environ.get("BRIDLE_ENABLE_PAYMENTS", "").lower() == "true"

agent = create_agent(
    model=os.environ.get("DEMO_MODEL", "anthropic:claude-sonnet-5-5"),
    tools=bridle_tools(client, payments=payments),
    system_prompt=(
        "You manage a small testnet budget through Bridle. Check the policy before paying. "
        "If Bridle rejects a payment, report the reason; never retry it with a different amount."
    ),
)

destination = os.environ.get("DEMO_DESTINATION", "an allowlisted address")
request = f"Check my Bridle policy and today's budget. If {destination} is allowlisted and the budget allows it, pay it 0.1 XLM (1000000)."
if not payments:
    request = "Check my Bridle policy and today's budget, and summarise what I could still spend today."

result = agent.invoke({"messages": [{"role": "user", "content": request}]})
for message in result["messages"]:
    message.pretty_print()
