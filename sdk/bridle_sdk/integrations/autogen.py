"""Microsoft AutoGen integration using the current ``FunctionTool`` API.

Install with ``pip install "bridle-sdk[autogen]"``. This module performs no
AutoGen imports until ``bridle_tools()`` is called, so SDK users without the
optional extra can continue importing every other integration.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Coroutine
from typing import Any, Literal

from bridle_sdk.client import BridleClient
from bridle_sdk.integrations._schemas import ARGS
from bridle_sdk.tools import DESCRIPTIONS, PAYMENT_TOOLS, BridleToolError, BridleTools


def bridle_tools(source: BridleClient | BridleTools, *, payments: bool = True) -> list[Any]:
    """Create Microsoft AutoGen Core ``FunctionTool`` objects for Bridle."""

    try:
        from autogen_core.tools import FunctionTool
    except ImportError as exc:
        raise ImportError('AutoGen support requires "bridle-sdk[autogen]". Install it with pip.') from exc

    tools = source if isinstance(source, BridleTools) else BridleTools.for_client(source)
    out: list[Any] = []
    for name in ARGS:
        if name in PAYMENT_TOOLS and not (payments and tools.payments_enabled):
            continue

        call = _make_callable(tools, name)
        out.append(FunctionTool(call, description=DESCRIPTIONS[name], name=f"bridle_{name}"))

    return out


def _make_callable(tools: BridleTools, name: str) -> Callable[..., Coroutine[Any, Any, str]]:
    if name == "get_policy":

        async def get_policy(fresh: bool = False) -> str:
            return await _call(tools.get_policy(fresh=fresh), name)

        get_policy.__name__ = "bridle_get_policy"
        return get_policy

    if name == "get_spend_summary":

        async def get_spend_summary() -> str:
            return await _call(tools.get_spend_summary(), name)

        get_spend_summary.__name__ = "bridle_get_spend_summary"
        return get_spend_summary

    if name == "list_transactions":

        async def list_transactions(status: Literal["approved", "rejected"] | None = None, limit: int = 20) -> str:
            return await _call(tools.list_transactions(status=status, limit=limit), name)

        list_transactions.__name__ = "bridle_list_transactions"
        return list_transactions

    if name == "pay":

        async def pay(destination: str, amount: int, token: str = "native", resource: str | None = None) -> str:
            return await _call(tools.pay(destination, amount, token, resource), name)

        pay.__name__ = "bridle_pay"
        return pay

    async def fetch_paid_url(url: str, max_amount: int) -> str:
        return await _call(tools.fetch_paid_url(url, max_amount), name)

    fetch_paid_url.__name__ = "bridle_fetch_paid_url"
    return fetch_paid_url


async def _call(coro: Coroutine[Any, Any, dict], name: str) -> str:
    try:
        return json.dumps(await coro)
    except BridleToolError as exc:
        return json.dumps({"error": str(exc)})
    except Exception as exc:
        if name in PAYMENT_TOOLS:
            message = (
                f"Unexpected error ({type(exc).__name__}). The payment may or may not have gone through: "
                "check bridle_list_transactions before retrying."
            )
        else:
            message = f"Unexpected error ({type(exc).__name__}): {exc}"
        return json.dumps({"error": message})
