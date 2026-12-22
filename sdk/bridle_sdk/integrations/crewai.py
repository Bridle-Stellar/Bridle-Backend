"""
Bridle tools for CrewAI (`pip install "bridle-sdk[crewai]"`).

    from bridle_sdk import BridleClient
    from bridle_sdk.integrations.crewai import bridle_tools

    agent = Agent(role=..., goal=..., backstory=..., tools=bridle_tools(BridleClient(...)))

These tools never raise for a Bridle failure. CrewAI calls a tool again
when it raises, and retrying a payment whose outcome is unknown could pay
twice, so every failure is returned as the tool's output instead: a JSON
object {"error": "..."} that tells the model what happened and whether
anything was paid.
"""


from __future__ import annotations

import json
from typing import Any

from crewai.tools import BaseTool
from pydantic import PrivateAttr

from bridle_sdk.client import BridleClient
from bridle_sdk.integrations._schemas import ARGS
from bridle_sdk.tools import DESCRIPTIONS, PAYMENT_TOOLS, BridleToolError, BridleTools, run_sync


class BridleCrewTool(BaseTool):
    """One Bridle tool. Built by bridle_tools(); not meant to be subclassed."""

    _method: str = PrivateAttr()
    _tools: BridleTools = PrivateAttr()

    def __init__(self, tools: BridleTools, method: str, **data: Any):
        super().__init__(name=f"bridle_{method}", description=DESCRIPTIONS[method], args_schema=ARGS[method], **data)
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


def bridle_tools(source: BridleClient | BridleTools, *, payments: bool = True) -> list[BaseTool]:
    """CrewAI tools for Bridle. `payments=False` leaves out `pay` and
    `fetch_paid_url` even when the client could pay."""
    tools = source if isinstance(source, BridleTools) else BridleTools.for_client(source)
    return [BridleCrewTool(tools, name) for name in ARGS if name not in PAYMENT_TOOLS or (payments and tools.payments_enabled)]
