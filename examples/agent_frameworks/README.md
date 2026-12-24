# Agent framework examples (testnet only)

Bridle's tools for LangChain, CrewAI, and Microsoft AutoGen Core, from `bridle-sdk`:

```python
from bridle_sdk.integrations.langchain import bridle_tools  # pip install "bridle-sdk[langchain]"
from bridle_sdk.integrations.crewai import bridle_tools  # pip install "bridle-sdk[crewai]"
from bridle_sdk.integrations.autogen import bridle_tools  # pip install "bridle-sdk[autogen]"

tools = bridle_tools(client)  # read-only tools + pay + fetch_paid_url
tools = bridle_tools(client, payments=False)  # read-only tools only
```

| Tool | |
|---|---|
| `bridle_get_policy` | On-chain policy: allowlist, caps, kill switch, today's spend |
| `bridle_get_spend_summary` | Spent, cap and remaining today |
| `bridle_list_transactions` | Recent attempts and rejection reasons |
| `bridle_pay` | `BridleClient.pay()` |
| `bridle_fetch_paid_url` | `BridleClient.fetch()`: GET, paying x402 up to `max_amount` |

The model never sees the agent's secret key or the API key; they stay in
the `BridleClient`. Every payment goes through the contract's on-chain check
and the SDK's verify-before-signing, as with `pay()`.

How failures reach the model:

- **LangChain**: a Bridle rejection raises `ToolException`, and the tools
  set `handle_tool_error=True`, so the model gets the reason as the tool's
  output. Invalid arguments raise a validation error before Bridle is called.
- **CrewAI**: CrewAI calls a tool again when it raises. Retrying a payment
  whose outcome is unknown could pay twice, so these tools never raise for a
  failure: they return `{"error": "..."}` saying what happened and whether
  anything was paid.
- **AutoGen**: tools use Microsoft AutoGen Core `FunctionTool`; failures return
  `{"error": "..."}` and payment failures avoid raising to prevent retries.

## Run the examples

Both use Claude through the framework's Anthropic integration; set
`DEMO_MODEL` to use another model.

```bash
export BRIDLE_RELAY_URL=http://127.0.0.1:8000 BRIDLE_API_KEY=brdl_... \
       BRIDLE_CONTRACT_ID=C... BRIDLE_AGENT_SECRET_KEY=S... ANTHROPIC_API_KEY=...
python langchain_agent.py      # read-only: checks the policy and budget
BRIDLE_ENABLE_PAYMENTS=true DEMO_DESTINATION=G... python crewai_agent.py
```

Payments are off unless `BRIDLE_ENABLE_PAYMENTS=true`. Use a testnet agent
key and a contract on testnet.

**Status.** The tools are tested through each framework's own tool
interface (`sdk/tests/test_integration_*.py`, run in CI). These two scripts
need an LLM API key and have not been run end to end by the maintainers.
