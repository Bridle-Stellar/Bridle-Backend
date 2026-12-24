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
Python 3.10 through 3.13. On every pull request CI also builds the wheel and
installs it into clean virtualenvs to check that the base package imports
without optional extras and that the `bridle-mcp` entry point works with the
`[mcp]` extra. Not yet published to PyPI.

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

An `async def` agent loop can use `BridleAsyncClient` (which mirrors the `BridleClient` API and supports `async with`) or `await client.pay_async(...)`:

```python
from bridle_sdk import BridleAsyncClient

async with BridleAsyncClient(relay_url="https://your-bridle-instance", agent_secret_key="S...", api_key="brdl_...") as client:
    result = await client.pay(destination="GDESTINATION...", amount="1000000", token="native")
```

For native XLM amounts, `decimal_to_stroops("1.25")` converts an exact
decimal amount to `12500000` stroops, and `stroops_to_decimal(12500000)`
returns an exact `Decimal`. These helpers reject floats, non-positive values,
and amounts that cannot be represented at seven decimal places. `pay()`
continues to accept integer stroops or their integer string representation.

### Typed responses

Payment responses are Pydantic models. Attribute access remains the
backwards-compatible API, while `model_dump()`, `model_validate()`, and static
type checking provide typed access and validation:

```python
result = client.pay(destination="GDESTINATION...", amount="1000000")
print(result.status, result.transaction_id)
print(result.model_dump())  # JSON-serialisable dictionary
```

Existing code that reads attributes on `PaymentResult` or `X402Payment` does
not need to change. Unknown fields in relay responses are ignored for forward
compatibility. The package includes `py.typed`, and Pydantic validates response
field types before the SDK exposes them.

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

## API reference

Every public class and function, generated from the docstrings with
[pdoc](https://pdoc.dev). CI builds it on every pull request and push to
`main`: open a [CI run](https://github.com/Bridle-Stellar/Bridle-Backend/actions/workflows/ci.yml)
and download the `sdk-api-reference` artifact. To build it yourself, from
`sdk/`:

```bash
pip install ".[docs,mcp,langchain]"
pdoc -d google -o api-docs bridle_sdk bridle_sdk.client bridle_sdk.exceptions bridle_sdk.x402 \
  bridle_sdk.tools bridle_sdk.mcp_server bridle_sdk.integrations.langchain
```

Then open `api-docs/index.html`. The CrewAI adapter is left out because
`crewai` and `mcp` can't be installed together; its `bridle_tools()` takes
the same arguments as the LangChain one.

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

# After a successful response, the SDK reports the settlement hash back to the
# relay and exposes it on the payment object:
# result.payment.settlement_tx_hash
print(result.response.status_code, result.payment)
```

### SSRF Protection

For security, `fetch()` validates that the resolved hostname is not in a
private, loopback, link-local, or cloud-metadata IP range. This blocks
SSRF (Server-Side Request Forgery) attacks where an adversary attempts to
steer agent-controlled requests to internal services.

Blocked ranges include:

- **RFC 1918 private ranges**: 10.0.0.0/8, 172.16.0.0/12, 192.168.0.0/16
- **Loopback**: 127.0.0.0/8 (IPv4) and ::1 (IPv6)
- **Link-local**: 169.254.0.0/16 and fe80::/10
- **Cloud metadata**: 169.254.169.254 (AWS EC2 metadata)
- **Other reserved ranges**: per RFC 5735 and RFC 4291

A blocked URL raises `X402Error` before any HTTP request is made. DNS
resolution failures are allowed to pass (important for mock testing).

For testing environments where you need to access local or private IPs,
set `BRIDLE_ALLOW_PRIVATE_IPS=1`:

```bash
export BRIDLE_ALLOW_PRIVATE_IPS=1
# now fetch() allows private IPs; use only in controlled test environments
```

The API key goes only to the relay, never to the paid API. Bridle gates
and records x402 payments but does not settle them, so it cannot stop
other code holding the agent's key from paying directly. The backend's
`docs/X402_DESIGN.md` covers the protocol sources and trust model.

## LangChain and CrewAI

```python
from bridle_sdk.integrations.langchain import bridle_tools  # pip install "bridle-sdk[langchain]"
from bridle_sdk.integrations.crewai import bridle_tools  # pip install "bridle-sdk[crewai]"

tools = bridle_tools(client)  # policy tools + pay + fetch_paid_url
tools = bridle_tools(client, payments=False)  # read-only
```

The same tools as the MCP server below, as LangChain `StructuredTool`s or
CrewAI `BaseTool`s. A Bridle rejection reaches the model as the tool's
output. The CrewAI tools never raise, because CrewAI calls a tool again
when it raises, and a retried payment could pay twice. The backend repo's
`examples/agent_frameworks` has a runnable agent for each.

## Command line

The SDK installs a `bridle` command for checking an agent's budget from a
terminal or a script. It only reads `GET /policy` from the relay: nothing is
signed or paid, and no agent secret key is needed. Amounts are integers in
the token's smallest unit.

```bash
export BRIDLE_RELAY_URL=https://your-bridle-instance
export BRIDLE_API_KEY=brdl_...                # if the relay requires one

bridle status                                 # spent, remaining, cap, per-call max, kill switch
bridle check --min-remaining 5000000          # exit 0 if the agent can spend at least that today
bridle preview 2500000 --destination G...     # would this payment pass, and what is left after it?
```

`check` fails when the kill switch is active or less than `--min-remaining`
(default 1) is left today. `preview` applies the relay's own pre-check in the
same order (kill switch, allowlist, per-call maximum, daily cap) and reports
the reason a payment would be rejected; without `--destination` it skips the
allowlist. The contract stays the authority on a real payment.

Every command accepts `--relay-url` and `--api-key` (overriding the
environment), `--fresh` (bypass the relay's policy cache), `--timeout` and
`--json` (print the result as a JSON object; a relay error is printed as
`{"error": "relay_error", "message": ...}`).

| Exit code | Meaning |
|---|---|
| `0` | OK: status read, check passed, or preview would be approved |
| `1` | check failed, or preview would be rejected |
| `2` | usage or configuration error (e.g. no relay URL) |
| `3` | the relay could not be reached or answered with an error |

## MCP server

`bridle-sdk[mcp]` adds `bridle-mcp`, a [Model Context Protocol](https://modelcontextprotocol.io)
server (stdio) built on the official MCP Python SDK 2.x. It gives an AI
agent these tools:

| Tool | What it does | Registered |
|---|---|---|
| `get_policy` | On-chain policy: allowlist, caps, kill switch, today's spend | always |
| `get_spend_summary` | Spent, cap and remaining for today | always |
| `list_transactions` | Recent payment attempts and rejection reasons | always |
| `pay` | `BridleClient.pay_async()` | only with `BRIDLE_MCP_ENABLE_PAYMENTS=true` |
| `fetch_paid_url` | `BridleClient.fetch_async()` (GET, pays x402 up to a required `max_amount`) | only with `BRIDLE_MCP_ENABLE_PAYMENTS=true` |

It also exposes the read-only MCP resource `bridle://status` (`application/json`), which returns the current on-chain policy and remaining daily budget.

```bash
pip install "bridle-sdk[mcp]"
```

The MCP tool list and schemas are snapshot-tested for both read-only and
payments-enabled configurations. To regenerate the snapshot after reviewing
an intentional tool change:

```bash
cd sdk
python tests/mcp_schema_snapshot.py
```

`bridle-mcp` runs as its own process, so give it its own environment if your
agent uses CrewAI: crewai 1.15 requires `mcp<2`, and `bridle-mcp` is built
on `mcp` 2.x, so `bridle-sdk[mcp]` and `bridle-sdk[crewai]` cannot be
installed together.

Configuration is read from the environment only, so the agent's secret key
and the API key never pass through the model or appear as tool arguments:

| Variable | |
|---|---|
| `BRIDLE_RELAY_URL` | Required |
| `BRIDLE_API_KEY` | The relay API key |
| `BRIDLE_MCP_ENABLE_PAYMENTS` | `true` to register `pay` and `fetch_paid_url`. Off by default. |
| `BRIDLE_AGENT_SECRET_KEY`, `BRIDLE_CONTRACT_ID`, `BRIDLE_NETWORK_PASSPHRASE` | Required when payments are on. The contract and network are pinned, as recommended above. |

Claude Code:

```bash
claude mcp add bridle -e BRIDLE_RELAY_URL=https://your-bridle-instance -e BRIDLE_API_KEY=brdl_... -- bridle-mcp
```

Claude Desktop (`claude_desktop_config.json`; use the absolute path of
`bridle-mcp` in your environment):

```json
{
  "mcpServers": {
    "bridle": {
      "command": "/absolute/path/to/bridle-mcp",
      "env": {"BRIDLE_RELAY_URL": "https://your-bridle-instance", "BRIDLE_API_KEY": "brdl_..."}
    }
  }
}
```

What protects the money is the Bridle contract, not the MCP host: every
payment goes through the same on-chain check and verify-before-signing as
`pay()`. The payment tools carry MCP annotations (`destructive_hint`,
`read_only_hint=False`), but the MCP spec calls annotations hints, so do
not rely on a host to ask before calling them. A rejection comes back as a
tool error with the contract's reason.

## Microsoft AutoGen

The optional integration uses the current Microsoft AutoGen Core
`FunctionTool` API (`autogen-core>=0.4,<1`):

```bash
pip install "bridle-sdk[autogen]"
```

```python
from bridle_sdk.integrations.autogen import bridle_tools

tools = bridle_tools(client)  # policy tools + pay + fetch_paid_url
read_only_tools = bridle_tools(client, payments=False)
```

The module guards the optional import; importing it without `autogen-core`
only raises `ImportError` when `bridle_tools()` is called. Bridle failures are
returned as JSON `{"error": "..."}` values, and payment failures avoid
raising so AutoGen does not automatically retry an uncertain payment.
