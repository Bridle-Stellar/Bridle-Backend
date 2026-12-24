from __future__ import annotations

import json
import sys
import types
from dataclasses import dataclass
from typing import Any

import pytest

from bridle_sdk.tools import PAYMENT_TOOLS, BridleToolError, BridleTools


@dataclass
class _FakeFunctionTool:
    fn: Any
    async_fn: Any
    name: str
    description: str
    fn_schema: Any

    @classmethod
    def from_defaults(cls, **kwargs: Any) -> _FakeFunctionTool:
        return cls(**kwargs)


def _load_llamaindex_module(monkeypatch: pytest.MonkeyPatch):
    core_mod = types.ModuleType("llama_index.core")
    tools_mod = types.ModuleType("llama_index.core.tools")
    tools_mod.FunctionTool = _FakeFunctionTool  # type: ignore[attr-defined]
    pkg_mod = types.ModuleType("llama_index")
    monkeypatch.setitem(sys.modules, "llama_index", pkg_mod)
    monkeypatch.setitem(sys.modules, "llama_index.core", core_mod)
    monkeypatch.setitem(sys.modules, "llama_index.core.tools", tools_mod)
    sys.modules.pop("bridle_sdk.integrations.llamaindex", None)
    import importlib

    return importlib.import_module("bridle_sdk.integrations.llamaindex")


def test_llamaindex_tools_respect_payments_flag(monkeypatch: pytest.MonkeyPatch) -> None:
    mod = _load_llamaindex_module(monkeypatch)
    read_only = BridleTools("https://relay.example")
    tools = mod.bridle_tools(read_only, payments=True)
    names = [t.name for t in tools]
    for p in PAYMENT_TOOLS:
        assert f"bridle_{p}" not in names
    assert "bridle_get_policy" in names


@pytest.mark.asyncio
async def test_llamaindex_tool_returns_json_error_on_bridle_tool_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mod = _load_llamaindex_module(monkeypatch)

    async def failing_method(**_kwargs: Any) -> dict:
        raise BridleToolError("policy rejected")

    wrapped = mod._async(failing_method)
    raw = await wrapped()
    assert json.loads(raw) == {"error": "policy rejected"}
