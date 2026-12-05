"""
A CrewAI crew that pays through Bridle. TESTNET ONLY.

    pip install "bridle-sdk[crewai]" "crewai[anthropic]"
    python crewai_agent.py

Environment: see README.md next to this file.
"""

from __future__ import annotations

import os

from crewai import LLM, Agent, Crew, Task

from bridle_sdk import BridleClient
from bridle_sdk.integrations.crewai import bridle_tools

client = BridleClient(
    relay_url=os.environ.get("BRIDLE_RELAY_URL", "http://127.0.0.1:8000"),
    agent_secret_key=os.environ["BRIDLE_AGENT_SECRET_KEY"],
    api_key=os.environ["BRIDLE_API_KEY"],
    contract_id=os.environ["BRIDLE_CONTRACT_ID"],
    network_passphrase="Test SDF Network ; September 2015",
    timeout=60,
)
payments = os.environ.get("BRIDLE_ENABLE_PAYMENTS", "").lower() == "true"

treasurer = Agent(
    role="Treasurer",
    goal="Make only the payments the Bridle policy allows, and report every rejection with its reason.",
    backstory="You manage a small testnet budget. A Bridle rejection is final; you never retry it with a different amount.",
    tools=bridle_tools(client, payments=payments),
    llm=LLM(model=os.environ.get("DEMO_MODEL", "anthropic/claude-sonnet-5-5")),
)

destination = os.environ.get("DEMO_DESTINATION", "an allowlisted address")
if payments:
    description = (
        f"Check the Bridle policy and today's budget. If {destination} is allowlisted and the budget allows it, pay it 0.1 XLM (1000000)."
    )
else:
    description = "Check the Bridle policy and today's budget, and summarise what can still be spent today."
task = Task(
    description=description, expected_output="What was checked, what was paid (with the Bridle transaction ID) or why not.", agent=treasurer
)

print(Crew(agents=[treasurer], tasks=[task]).kickoff())
