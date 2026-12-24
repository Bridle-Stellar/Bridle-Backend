import sys
from types import ModuleType

import pytest

from bridle_sdk import BridleRejected
from bridle_sdk.integrations.autogen import bridle_tools
from bridle_sdk.tools import BridleTools


class FakeFunctionTool:
    def __init__(self, func, description, name=None):
        self.func = func
        self.description = description
        self.name = name


class FakeBridle:
    def __init__(self, error=None):
        self.error = error

    async def pay_async(self, **kwargs):
        if self.error:
            raise self.error
        return None


def _fake_autogen(monkeypatch):
    core = ModuleType("autogen_core")
    tools = ModuleType("autogen_core.tools")
    tools.FunctionTool = FakeFunctionTool
    core.tools = tools
    monkeypatch.setitem(sys.modules, "autogen_core", core)
    monkeypatch.setitem(sys.modules, "autogen_core.tools", tools)


def test_autogen_tools_wrap_current_function_tool_api(monkeypatch):
    _fake_autogen(monkeypatch)
    source = BridleTools("http://relay.test", client=FakeBridle())

    tools = bridle_tools(source)

    assert {tool.name for tool in tools} >= {
        "bridle_get_policy",
        "bridle_get_spend_summary",
        "bridle_list_transactions",
        "bridle_pay",
        "bridle_fetch_paid_url",
    }


def test_autogen_payments_can_be_disabled(monkeypatch):
    _fake_autogen(monkeypatch)
    source = BridleTools("http://relay.test", client=FakeBridle())

    tools = bridle_tools(source, payments=False)

    assert all(not tool.name.startswith("bridle_pay") and not tool.name.startswith("bridle_fetch_paid_url") for tool in tools)


@pytest.mark.asyncio
async def test_autogen_wrapper_returns_rejection_as_error(monkeypatch):
    _fake_autogen(monkeypatch)
    source = BridleTools("http://relay.test", client=FakeBridle(BridleRejected("kill_switch_active", "paused", "t1")))

    tools = bridle_tools(source)
    pay = next(tool for tool in tools if tool.name == "bridle_pay")

    result = await pay.func(destination="GDEST", amount=5)

    assert "kill_switch_active" in result


def test_autogen_import_is_guarded(monkeypatch):
    real_import = __import__

    def without_autogen(name, *args, **kwargs):
        if name.startswith("autogen_core"):
            raise ImportError("missing optional dependency")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr("builtins.__import__", without_autogen)

    with pytest.raises(ImportError, match="bridle-sdk\\[autogen\\]"):
        bridle_tools(BridleTools("http://relay.test"))
