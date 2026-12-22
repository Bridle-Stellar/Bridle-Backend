"""
Bridle tools for LlamaIndex (`pip install "bridle-sdk[llamaindex]"`).

    from bridle_sdk import BridleClient
    from bridle_sdk.integrations.llamaindex import bridle_tools

    tools = bridle_tools(BridleClient(...))            # read-only + payments
    tools = bridle_tools(BridleClient(...), payments=False)  # read-only

Each tool is a `llama_index.core.tools.FunctionTool` with both sync and async
implementations. Bridle failures the model can act on (a policy rejection, a bad
argument) are returned as JSON error strings; anything unexpected propagates.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Coroutine
from typing import Any

try:
    from llama_index.core.tools import FunctionTool
except ImportError as exc:  # pragma: no cover - exercised when extra is missing
    raise ImportError(
        'LlamaIndex integration requires llama-index-core. Install with: pip install "bridle-sdk[llamaindex]"'
    ) from exc

from bridle_sdk.client import BridleClient
from bridle_sdk.integrations._schemas import ARGS
from bridle_sdk.tools import DESCRIPTIONS, PAYMENT_TOOLS, BridleToolError, BridleTools, run_sync


def bridle_tools(source: BridleClient | BridleTools, *, payments: bool = True) -> list[FunctionTool]:
    """LlamaIndex tools for Bridle. `payments=False` leaves out `pay` and
    `fetch_paid_url` even when the client could pay."""
    tools = source if isinstance(source, BridleTools) else BridleTools.for_client(source)
    out: list[FunctionTool] = []
    for name, model in ARGS.items():
        if name in PAYMENT_TOOLS and not (payments and tools.payments_enabled):
            continue
        method = getattr(tools, name)
        out.append(
            FunctionTool.from_defaults(
                fn=_sync(method),
                async_fn=_async(method),
                name=f"bridle_{name}",
                description=DESCRIPTIONS[name],
                fn_schema=model,
            )
        )
    return out


def _async(method: Callable[..., Coroutine[Any, Any, dict]]) -> Callable[..., Coroutine[Any, Any, str]]:
    async def call(**kwargs: Any) -> str:
        try:
            return json.dumps(await method(**kwargs))
        except BridleToolError as exc:
            return json.dumps({"error": str(exc)})

    return call


def _sync(method: Callable[..., Coroutine[Any, Any, dict]]) -> Callable[..., str]:
    acall = _async(method)

    def call(**kwargs: Any) -> str:
        return run_sync(acall(**kwargs))

    return call
