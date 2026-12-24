# Writing a new framework integration

This guide explains how to add an agent-framework adapter under `sdk/bridle_sdk/integrations/`, using the CrewAI adapter (`sdk/bridle_sdk/integrations/crewai.py`) as the worked example.

All adapters wrap the framework-neutral `BridleTools` class in `sdk/bridle_sdk/tools.py`. They do not implement policy logic themselves — payments always go through `BridleClient`, so the on-chain Soroban contract and verify-before-signing decide every spend.

## Overview

Each integration consists of:

1. Shared argument schemas in `sdk/bridle_sdk/integrations/_schemas.py` (reused by every adapter).
2. An adapter module in `sdk/bridle_sdk/integrations/<framework>.py` exposing `bridle_tools(...)`.
3. An optional dependency extra in `sdk/pyproject.toml` (plus a mention in `sdk/bridle_sdk/integrations/__init__.py`).
4. Tests in `sdk/tests/test_integration_<framework>.py` using the shared fakes in `sdk/tests/tool_fakes.py`.

## 1. Shared argument schemas (`_schemas.py`)

`sdk/bridle_sdk/integrations/_schemas.py` defines Pydantic models for every tool's arguments so all framework adapters validate inputs the same way:

- `GetPolicyArgs` — `fresh: bool = False`
- `NoArgs` — empty model for `get_spend_summary`
- `ListTransactionsArgs` — `status: Literal["approved", "rejected"] | None = None`, `limit: int = Field(default=20, ge=1, le=MAX_PAGE)` (where `MAX_PAGE` is imported from `bridle_sdk.tools`)
- `PayArgs` — `destination: str`, `amount: int = Field(gt=0)`, `token: str = "native"`, `resource: str | None = None`
- `FetchPaidUrlArgs` — `url: str`, `max_amount: int = Field(gt=0)`

They are collected in the `ARGS` dictionary mapping each `BridleTools` method name to its schema:

```python
ARGS: dict[str, type[BaseModel]] = {
    "get_policy": GetPolicyArgs,
    "get_spend_summary": NoArgs,
    "list_transactions": ListTransactionsArgs,
    "pay": PayArgs,
    "fetch_paid_url": FetchPaidUrlArgs,
}
```

You normally do not need to modify `_schemas.py` when adding a new framework adapter — iterate over `ARGS` directly so the new adapter automatically stays in sync with the tool set.

## 2. The tool adapter (`crewai.py` worked example)

Create `sdk/bridle_sdk/integrations/<framework>.py`. The adapter should:

- Import the framework at module top level so missing optional dependencies fail clearly (users install `bridle-sdk[<framework>]`).
- Reuse `ARGS` from `bridle_sdk.integrations._schemas`.
- Reuse `DESCRIPTIONS`, `PAYMENT_TOOLS`, `BridleToolError`, `BridleTools`, and `run_sync` from `bridle_sdk.tools`.
- Expose tools named `f"bridle_{method}"` with description `DESCRIPTIONS[method]` and schema `ARGS[method]`.
- Provide both sync and async execution (using `run_sync(self._arun(**kwargs))` for the sync wrapper).

### Tool wrapper class

In `sdk/bridle_sdk/integrations/crewai.py`, `BridleCrewTool` subclasses CrewAI's `BaseTool` and stores `_method` and `_tools` as Pydantic `PrivateAttr` fields:

```python
class BridleCrewTool(BaseTool):
    """One Bridle tool. Built by bridle_tools(); not meant to be subclassed."""

    _method: str = PrivateAttr()
    _tools: BridleTools = PrivateAttr()

    def __init__(self, tools: BridleTools, method: str, **data: Any):
        super().__init__(
            name=f"bridle_{method}",
            description=DESCRIPTIONS[method],
            args_schema=ARGS[method],
            **data,
        )
        self._tools = tools
        self._method = method

    def _run(self, **kwargs: Any) -> str:
        return run_sync(self._arun(**kwargs))

    async def _arun(self, **kwargs: Any) -> str:
        try:
            return json.dumps(await getattr(self._tools, self._method)(**kwargs))
        except BridleToolError as exc:
            return json.dumps({"error": str(exc)})
        except Exception as exc:  # noqa: BLE001 - raising would make CrewAI retry, see the module docstring
            if self._method in PAYMENT_TOOLS:
                message = (
                    f"Unexpected error ({type(exc).__name__}). The payment may or may not have gone through: "
                    "check bridle_list_transactions before retrying."
                )
            else:
                message = f"Unexpected error ({type(exc).__name__}): {exc}"
            return json.dumps({"error": message})
```

### Error handling convention

Follow your target framework's retry and error conventions carefully:

- **CrewAI** retries a tool when it raises. Retrying a payment whose outcome is unknown could pay twice, so `BridleCrewTool` never raises for a Bridle failure or unexpected exception — it returns `json.dumps({"error": ...})` instead. For `PAYMENT_TOOLS` (`pay`, `fetch_paid_url`), the error tells the model the payment may or may not have gone through and to check `bridle_list_transactions` before retrying.
- **LangChain** (`sdk/bridle_sdk/integrations/langchain.py`) wraps `BridleToolError` in `ToolException` with `handle_tool_error=True` so actionable errors are returned as tool output, while unexpected errors propagate.

### The `bridle_tools` factory

Every adapter exposes a `bridle_tools` function accepting either a `BridleClient` or an existing `BridleTools` instance, plus a keyword-only `payments: bool = True` flag:

```python
def bridle_tools(source: BridleClient | BridleTools, *, payments: bool = True) -> list[BaseTool]:
    """CrewAI tools for Bridle. `payments=False` leaves out `pay` and
    `fetch_paid_url` even when the client could pay."""
    tools = source if isinstance(source, BridleTools) else BridleTools.for_client(source)
    return [
        BridleCrewTool(tools, name)
        for name in ARGS
        if name not in PAYMENT_TOOLS or (payments and tools.payments_enabled)
    ]
```

Payment tools (`PAYMENT_TOOLS`) must only be included when both `payments` is `True` and `tools.payments_enabled` is `True`.

## 3. Packaging and exports

1. Add an optional dependency extra in `sdk/pyproject.toml` under `[project.optional-dependencies]`:
   ```toml
   <framework> = ["<package>>=X.Y,<Z"]
   ```
   Document any Python version bounds or dependency conflicts in the comment above it.
2. Update the module docstring in `sdk/bridle_sdk/integrations/__init__.py` to mention `` `bridle-sdk[<framework>]` ``.

## 4. Required tests (`test_integration_crewai.py` worked example)

Add `sdk/tests/test_integration_<framework>.py`. Tests must not call a real LLM, touch the network, or import `app`.

At the top of the test file, skip cleanly when the optional framework package is not installed:

```python
import pytest

pytest.importorskip("crewai")
```

Use the shared fakes from `sdk/tests/tool_fakes.py`:

- `RELAY` — base URL (`"http://relay.test"`)
- `Relay` — `httpx.MockTransport`-backed fake relay for read-only calls (`get_policy`, `get_spend_summary`, `list_transactions`)
- `FakeBridle` — fake `BridleClient` recording calls in `.calls` and returning configured results or raising configured errors

Cover these behaviors (names from `sdk/tests/test_integration_crewai.py`):

| Test | What it guarantees |
| --- | --- |
| `test_tool_sets` | Without a client, only read-only tools (`bridle_get_policy`, `bridle_get_spend_summary`, `bridle_list_transactions`) are returned; with a paying client, `bridle_pay` and `bridle_fetch_paid_url` are included. |
| `test_run_reads_the_relay` | Running a read tool synchronously calls the relay with the expected query parameters and returns parsed JSON output. |
| `test_pay_approved` | Synchronous payment returns the approved result and invokes `pay_async` exactly once. |
| `test_async_pay_approved` | Asynchronous payment returns the approved result and invokes `pay_async` exactly once. |
| `test_rejection_is_output_not_an_exception` | A `BridleRejected` error is returned in the tool output (not raised) with the rejection reason and `"Nothing was paid"`, and `pay_async` is called once. |
| `test_unexpected_payment_error_is_output_and_warns_against_retrying` | An unexpected error (e.g. `RuntimeError`) on a payment tool is returned as output warning that the payment may or may not have gone through, and `pay_async` is called once. (Adapt if your framework intentionally propagates unexpected errors, as LangChain does.) |
| `test_invalid_arguments_never_reach_bridle` | Invalid arguments according to `_schemas.py` (e.g. `amount=0`) raise a validation error and never call Bridle (`fake.calls == []`). |

## 5. Running checks

Before opening a PR, run the standard repository checks:

```bash
ruff check .
ruff format --check .
mypy
pytest --cov
```

If you changed anything under `sdk/`, also run the SDK test suite in isolation:

```bash
cd sdk && pip install ".[test]" && python -m pytest tests
```

To run the new adapter's tests specifically, install its extra first (for example `pip install ".[test,crewai]"`).
