"""
bridle_sdk.integrations.langchain, exercised through LangChain's own tool
interface (invoke/ainvoke), without an LLM.
"""

import json

import pytest

pytest.importorskip("langchain_core")

from tool_fakes import RELAY, FakeBridle, Relay  # noqa: E402

from bridle_sdk import BridleRejected, PaymentResult  # noqa: E402
from bridle_sdk.integrations.langchain import bridle_tools  # noqa: E402
from bridle_sdk.tools import BridleTools  # noqa: E402

APPROVED = PaymentResult(status="approved", transaction_id="t1", destination="GDEST", amount="5", token="native", contract_tx_hash="c")


def _by_name(tools):
    return {t.name: t for t in tools}


def test_tool_sets():
    read_only = _by_name(bridle_tools(BridleTools(RELAY, http_factory=Relay().factory())))
    assert set(read_only) == {"bridle_get_policy", "bridle_get_spend_summary", "bridle_list_transactions"}
    paying = BridleTools(RELAY, client=FakeBridle(), http_factory=Relay().factory())
    assert {"bridle_pay", "bridle_fetch_paid_url"} <= set(_by_name(bridle_tools(paying)))
    assert "bridle_pay" not in _by_name(bridle_tools(paying, payments=False))


def test_schema_comes_from_the_shared_models():
    paying = BridleTools(RELAY, client=FakeBridle(), http_factory=Relay().factory())
    args = _by_name(bridle_tools(paying))["bridle_pay"].args
    assert set(args) == {"destination", "amount", "token", "resource"}
    assert args["amount"]["exclusiveMinimum"] == 0


def test_sync_invoke_reads_the_relay():
    relay = Relay(body={"daily_cap": 100})
    tool = _by_name(bridle_tools(BridleTools(RELAY, http_factory=relay.factory())))["bridle_get_policy"]
    assert json.loads(tool.invoke({"fresh": True})) == {"daily_cap": 100}
    assert relay.requests[0].url.params["fresh"] == "true"


async def test_async_pay_approved():
    fake = FakeBridle(pay_result=APPROVED)
    tool = _by_name(bridle_tools(BridleTools(RELAY, client=fake, http_factory=Relay().factory())))["bridle_pay"]
    out = json.loads(await tool.ainvoke({"destination": "GDEST", "amount": 5}))
    assert out["status"] == "approved"
    assert fake.calls == [("pay", {"destination": "GDEST", "amount": 5, "token": "native", "resource": None})]


async def test_rejection_is_returned_to_the_model_not_raised():
    fake = FakeBridle(error=BridleRejected("daily_cap_exceeded", "over the cap", "t2"))
    tool = _by_name(bridle_tools(BridleTools(RELAY, client=fake, http_factory=Relay().factory())))["bridle_pay"]
    out = await tool.ainvoke({"destination": "GDEST", "amount": 5})
    assert "daily_cap_exceeded" in out and "Nothing was paid" in out


def test_invalid_arguments_never_reach_bridle():
    from pydantic import ValidationError

    fake = FakeBridle(pay_result=APPROVED)
    tool = _by_name(bridle_tools(BridleTools(RELAY, client=fake, http_factory=Relay().factory())))["bridle_pay"]
    with pytest.raises(ValidationError):
        tool.invoke({"destination": "GDEST", "amount": 0})
    assert fake.calls == []
