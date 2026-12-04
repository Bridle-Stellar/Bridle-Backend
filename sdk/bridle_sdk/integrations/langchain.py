"""
Bridle tools for LangChain (`pip install "bridle-sdk[langchain]"`).

    from bridle_sdk import BridleClient
    from bridle_sdk.integrations.langchain import bridle_tools

    tools = bridle_tools(BridleClient(...))            # read-only + payments
    tools = bridle_tools(BridleClient(...), payments=False)  # read-only

Each tool is a langchain_core StructuredTool with both sync and async
implementations. Bridle failures the model can act on (a policy rejection,
a bad argument) raise ToolException and are returned to the model as the
tool's output (`handle_tool_error=True`); anything unexpected propagates.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Coroutine
from typing import Any

from langchain_core.tools import StructuredTool, ToolException

from bridle_sdk.client import BridleClient
from bridle_sdk.integrations._schemas import ARGS
from bridle_sdk.tools import DESCRIPTIONS, PAYMENT_TOOLS, BridleToolError, BridleTools, run_sync


def bridle_tools(source: BridleClient | BridleTools, *, payments: bool = True) -> list[StructuredTool]:
    """LangChain tools for Bridle. `payments=False` leaves out `pay` and
    `fetch_paid_url` even when the client could pay."""
    tools = source if isinstance(source, BridleTools) else BridleTools.for_client(source)
    out = []
    for name, model in ARGS.items():
        if name in PAYMENT_TOOLS and not (payments and tools.payments_enabled):
            continue
        method = getattr(tools, name)
        out.append(
            StructuredTool.from_function(
                func=_sync(method),
                coroutine=_async(method),
                name=f"bridle_{name}",
                description=DESCRIPTIONS[name],
                args_schema=model,
                handle_tool_error=True,
            )
        )
    return out


def _async(method: Callable[..., Coroutine[Any, Any, dict]]) -> Callable[..., Coroutine[Any, Any, str]]:
    async def call(**kwargs: Any) -> str:
        try:
            return json.dumps(await method(**kwargs))
        except BridleToolError as exc:
            raise ToolException(str(exc)) from exc

    return call


def _sync(method: Callable[..., Coroutine[Any, Any, dict]]) -> Callable[..., str]:
    acall = _async(method)

    def call(**kwargs: Any) -> str:
        return run_sync(acall(**kwargs))

    return call
