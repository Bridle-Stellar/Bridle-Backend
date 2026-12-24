"""Microsoft AutoGen Core example for Bridle tools.

Install: pip install -e sdk/ "bridle-sdk[autogen]"
"""

from bridle_sdk import BridleClient
from bridle_sdk.integrations.autogen import bridle_tools

client = BridleClient(
    relay_url="https://your-bridle-instance",
    agent_secret_key="S...",
    api_key="brdl_...",
)

tools = bridle_tools(client)
print([tool.name for tool in tools])
