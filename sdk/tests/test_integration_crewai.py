"""
bridle_sdk.integrations.crewai, exercised through CrewAI's own tool
interface (run/arun), without an LLM. CrewAI calls a tool again when it
raises, so these tools must report every failure as output instead.
"""

import json

import pytest

pytest.importorskip("crewai")

from tool_fakes import RELAY, FakeBridle, Relay  # noqa: E402

from bridle_sdk import BridleRejected, PaymentResult  # noqa: E402
from bridle_sdk.integrations.crewai import bridle_tools  # noqa: E402
from bridle_sdk.tools import BridleTools  # noqa: E402

APPROVED = PaymentResult(status="approved", transaction_id="t1", destination="GDEST", amount="5", token="native", contract_tx_hash="c")


def _by_name(tools):
    return {t.name: t for t in tools}


def _paying(fake):
    return _by_name(bridle_tools(BridleTools(RELAY, client=fake, http_factory=Relay().factory())))


def test_tool_sets():
    assert set(_by_name(bridle_tools(BridleTools(RELAY, http_factory=Relay().factory())))) == {
        "bridle_get_policy",
        "bridle_get_spend_summary",
        "bridle_list_transactions",
    }
    assert {"bridle_pay", "bridle_fetch_paid_url"} <= set(_paying(FakeBridle()))


def test_run_reads_the_relay():
    relay = Relay(body={"items": [], "total": 0})
    tool = _by_name(bridle_tools(BridleTools(RELAY, http_factory=relay.factory())))["bridle_list_transactions"]
    assert json.loads(tool.run(status="rejected", limit=5)) == {"items": [], "total": 0}
    assert dict(relay.requests[0].url.params) == {"limit": "5", "status": "rejected"}


def test_pay_approved():
    fake = FakeBridle(pay_result=APPROVED)
    out = json.loads(_paying(fake)["bridle_pay"].run(destination="GDEST", amount=5))
    assert out["status"] == "approved" and len(fake.calls) == 1


async def test_async_pay_approved():
    fake = FakeBridle(pay_result=APPROVED)
    out = json.loads(await _paying(fake)["bridle_pay"].arun(destination="GDEST", amount=5))
    assert out["status"] == "approved" and len(fake.calls) == 1


def test_rejection_is_output_not_an_exception():
    fake = FakeBridle(error=BridleRejected("destination_not_allowlisted", "not on the allowlist", "t2"))
    out = json.loads(_paying(fake)["bridle_pay"].run(destination="GDEST", amount=5))
    assert "destination_not_allowlisted" in out["error"] and "Nothing was paid" in out["error"]
    assert len(fake.calls) == 1


def test_unexpected_payment_error_is_output_and_warns_against_retrying():
    fake = FakeBridle(error=RuntimeError("connection reset after submit"))
    out = json.loads(_paying(fake)["bridle_pay"].run(destination="GDEST", amount=5))
    assert "may or may not have gone through" in out["error"]
    assert len(fake.calls) == 1


def test_invalid_arguments_never_reach_bridle():
    fake = FakeBridle(pay_result=APPROVED)
    with pytest.raises(ValueError):
        _paying(fake)["bridle_pay"].run(destination="GDEST", amount=0)
    assert fake.calls == []
