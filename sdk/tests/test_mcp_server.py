"""
The Bridle MCP server (bridle_sdk.mcp_server), driven in-process with the
MCP SDK's own Client. The relay is an httpx MockTransport and BridleClient
is a fake, so these tests are about the MCP layer: which tools exist,
that secrets never become tool arguments, that bad arguments never reach
the relay, and that a Bridle rejection is reported as a tool error.
BridleClient itself is tested in the other files.
"""

import json
from importlib import metadata

import httpx
import pytest

pytest.importorskip("mcp")
if int(metadata.version("mcp").split(".")[0]) < 2:
    pytest.skip("bridle-mcp needs mcp 2.x; this environment has 1.x (crewai pins it)", allow_module_level=True)

from mcp import Client  # noqa: E402
from mcp_schema_snapshot import SNAPSHOT_PATH, collect_tool_schemas  # noqa: E402
from tool_fakes import RELAY, FakeBridle, Relay  # noqa: E402

from bridle_sdk import BridleRejected, BridleVerificationError, PaymentResult, X402PaymentFailed  # noqa: E402
from bridle_sdk.mcp_server import ConfigError, MCPSettings, build_server  # noqa: E402
from bridle_sdk.x402 import FetchResult, X402Payment  # noqa: E402

READ_TOOLS = {"get_policy", "get_spend_summary", "list_transactions"}
PAY_TOOLS = {"pay", "fetch_paid_url"}
PAYING = MCPSettings(
    relay_url=RELAY,
    api_key="brdl_test",
    enable_payments=True,
    agent_secret_key="S-not-used-by-the-fake",
    contract_id="C-pinned",
    network_passphrase="Test SDF Network ; September 2015",
)


def _text(result) -> str:
    return "".join(c.text for c in result.content)


async def _tools(server) -> dict:
    async with Client(server) as c:
        return {t.name: t for t in (await c.list_tools()).tools}


async def _call(server, name, args):
    async with Client(server) as c:
        return await c.call_tool(name, args)


async def test_read_only_by_default():
    tools = await _tools(build_server(MCPSettings(relay_url=RELAY), http_factory=Relay().factory()))
    assert set(tools) == READ_TOOLS
    assert all(t.annotations.read_only_hint for t in tools.values())


async def test_payment_tools_are_opt_in_and_marked_as_spending():
    tools = await _tools(build_server(PAYING, client=FakeBridle(), http_factory=Relay().factory()))
    assert set(tools) == READ_TOOLS | PAY_TOOLS
    for name in PAY_TOOLS:
        a = tools[name].annotations
        assert a.read_only_hint is False and a.destructive_hint is True and a.idempotent_hint is False


async def test_tool_schemas_match_snapshot():
    expected = json.loads(SNAPSHOT_PATH.read_text(encoding="utf-8"))
    assert await collect_tool_schemas() == expected


async def test_no_tool_takes_a_secret_or_a_policy_override():
    tools = await _tools(build_server(PAYING, client=FakeBridle(), http_factory=Relay().factory()))
    params = {p for t in tools.values() for p in t.input_schema.get("properties", {})}
    assert params.isdisjoint({"agent_secret_key", "secret", "api_key", "contract_id", "network_passphrase", "relay_url"})


async def test_get_policy_reads_the_relay_with_the_api_key():
    relay = Relay(body={"daily_cap": 100, "kill_switch_active": False})
    result = await _call(build_server(MCPSettings(relay_url=RELAY), http_factory=relay.factory()), "get_policy", {"fresh": True})
    assert not result.is_error
    assert json.loads(_text(result)) == {"daily_cap": 100, "kill_switch_active": False}
    (request,) = relay.requests
    assert request.url.path == "/policy" and request.url.params["fresh"] == "true"
    assert request.headers["X-API-Key"] == "brdl_test"


async def test_list_transactions_filters_and_bounds_limit():
    relay = Relay(body={"items": [], "total": 0})
    server = build_server(MCPSettings(relay_url=RELAY), http_factory=relay.factory())
    ok = await _call(server, "list_transactions", {"status": "rejected", "limit": 5})
    assert not ok.is_error
    assert dict(relay.requests[0].url.params) == {"limit": "5", "status": "rejected"}

    for bad in ({"limit": 500}, {"limit": 0}, {"status": "pending"}):
        result = await _call(server, "list_transactions", bad)
        assert result.is_error
    assert len(relay.requests) == 1  # invalid arguments never reached the relay


async def test_relay_errors_are_tool_errors():
    relay = Relay(status=502, body={"detail": {"error": "policy_unavailable"}})
    result = await _call(build_server(MCPSettings(relay_url=RELAY), http_factory=relay.factory()), "get_spend_summary", {})
    assert result.is_error
    assert "502" in _text(result)


async def test_status_resource_is_listed_and_returns_policy_json():
    policy_body = {
        "token": "native",
        "daily_cap": 1000,
        "per_call_max": 200,
        "spent_today": 100,
        "remaining_today": 900,
        "kill_switch_active": False,
    }
    relay = Relay(body=policy_body)
    server = build_server(MCPSettings(relay_url=RELAY), http_factory=relay.factory())

    async with Client(server) as c:
        listed = await c.list_resources()
        by_uri = {str(r.uri): r for r in listed.resources}
        assert "bridle://status" in by_uri
        assert by_uri["bridle://status"].mime_type == "application/json"

        read_result = await c.read_resource("bridle://status")

    assert len(read_result.contents) == 1
    content = read_result.contents[0]
    assert str(content.uri) == "bridle://status"
    assert content.mime_type == "application/json"
    assert json.loads(content.text) == policy_body
    (request,) = relay.requests
    assert request.url.path == "/policy"
    assert request.headers["X-API-Key"] == "brdl_test"


async def test_status_resource_surfaces_relay_errors():
    relay = Relay(status=502, body={"detail": {"error": "policy_unavailable"}})
    server = build_server(MCPSettings(relay_url=RELAY), http_factory=relay.factory())

    async with Client(server) as c:
        with pytest.raises(Exception, match="502"):
            await c.read_resource("bridle://status")


async def test_pay_approved():
    fake = FakeBridle(
        pay_result=PaymentResult(
            status="approved",
            transaction_id="t1",
            destination="GDEST",
            amount="5",
            token="native",
            payment_tx_hash="p",
            contract_tx_hash="c",
            spent_today=5.0,
            remaining_today=95.0,
        )
    )
    server = build_server(PAYING, client=fake, http_factory=Relay().factory())
    result = await _call(server, "pay", {"destination": "GDEST", "amount": 5})
    assert not result.is_error
    assert json.loads(_text(result))["contract_tx_hash"] == "c"
    assert fake.calls == [("pay", {"destination": "GDEST", "amount": 5, "token": "native", "resource": None})]


async def test_pay_rejected_reports_the_reason_and_that_nothing_was_paid():
    fake = FakeBridle(error=BridleRejected("daily_cap_exceeded", "over today's cap", "t2"))
    result = await _call(build_server(PAYING, client=fake, http_factory=Relay().factory()), "pay", {"destination": "GDEST", "amount": 5})
    assert result.is_error
    assert "daily_cap_exceeded" in _text(result) and "Nothing was paid" in _text(result)


async def test_pay_refuses_non_positive_amounts_before_calling_bridle():
    fake = FakeBridle()
    server = build_server(PAYING, client=fake, http_factory=Relay().factory())
    for amount in (0, -5):
        assert (await _call(server, "pay", {"destination": "GDEST", "amount": amount})).is_error
    assert fake.calls == []


async def test_verification_failure_is_reported():
    fake = FakeBridle(error=BridleVerificationError("transfer amount differs"))
    result = await _call(build_server(PAYING, client=fake, http_factory=Relay().factory()), "pay", {"destination": "G", "amount": 1})
    assert result.is_error and "Refused to sign" in _text(result)


async def test_fetch_paid_url_returns_body_and_payment():
    response = httpx.Response(200, json={"forecast": "sunny"})
    payment = X402Payment(
        requirement={"amount": "10000", "asset": "CASSET", "payTo": "GPAY"},
        transaction_id="t3",
        contract_tx_hash="c3",
        settlement={"success": True},
        remaining_today=1.0,
    )
    fake = FakeBridle(fetch_result=FetchResult(response=response, payment=payment))
    server = build_server(PAYING, client=fake, http_factory=Relay().factory())
    result = await _call(server, "fetch_paid_url", {"url": "https://api.example/w", "max_amount": 20000})
    assert not result.is_error
    out = json.loads(_text(result))
    assert json.loads(out["body"]) == {"forecast": "sunny"} and out["truncated"] is False
    assert out["payment"]["pay_to"] == "GPAY" and out["payment"]["contract_tx_hash"] == "c3"
    assert fake.calls == [("fetch", "https://api.example/w", {"max_amount": 20000})]


async def test_fetch_paid_url_requires_http_and_a_positive_max_amount():
    fake = FakeBridle()
    server = build_server(PAYING, client=fake, http_factory=Relay().factory())
    assert (await _call(server, "fetch_paid_url", {"url": "file:///etc/passwd", "max_amount": 1})).is_error
    assert (await _call(server, "fetch_paid_url", {"url": "https://api.example/w"})).is_error
    assert (await _call(server, "fetch_paid_url", {"url": "https://api.example/w", "max_amount": 0})).is_error
    assert fake.calls == []


async def test_failed_settlement_says_the_spend_is_recorded():
    fake = FakeBridle(error=X402PaymentFailed("server answered 402 again", 402, None, "t4"))
    server = build_server(PAYING, client=fake, http_factory=Relay().factory())
    result = await _call(server, "fetch_paid_url", {"url": "https://api.example/w", "max_amount": 1})
    assert result.is_error
    assert "t4" in _text(result) and "do not retry" in _text(result)


def test_settings_from_env():
    s = MCPSettings.from_env({"BRIDLE_RELAY_URL": "https://relay.example", "BRIDLE_API_KEY": "k"})
    assert s.enable_payments is False and s.api_key == "k"

    with pytest.raises(ConfigError, match="BRIDLE_RELAY_URL"):
        MCPSettings.from_env({})
    with pytest.raises(ConfigError, match="BRIDLE_AGENT_SECRET_KEY, BRIDLE_CONTRACT_ID, BRIDLE_NETWORK_PASSPHRASE"):
        MCPSettings.from_env({"BRIDLE_RELAY_URL": "https://relay.example", "BRIDLE_MCP_ENABLE_PAYMENTS": "true"})
