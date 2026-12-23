"""
bridle_sdk.tools.BridleTools: the framework-neutral tool layer behind the
MCP server and the LangChain and CrewAI adapters. No framework needed.
"""

import asyncio

import httpx
import pytest
from tool_fakes import RELAY, FakeBridle, Relay

from bridle_sdk import BridleClient, BridleRejected
from bridle_sdk.exceptions import BridleUpstreamError
from bridle_sdk.tools import BridleToolError, BridleTools, run_sync


def _tools(client=None, relay=None):
    return BridleTools(RELAY, client=client, http_factory=(relay or Relay()).factory())


def test_without_a_client_payments_are_disabled():
    tools = _tools()
    assert tools.payments_enabled is False
    with pytest.raises(BridleToolError, match="not enabled"):
        asyncio.run(tools.pay("GDEST", 5))


def test_for_client_uses_the_clients_relay_and_key():
    from stellar_sdk import Keypair

    client = BridleClient("https://relay.example/", Keypair.random().secret, api_key="brdl_k")
    tools = BridleTools.for_client(client)
    assert tools.payments_enabled
    assert tools._relay_url == "https://relay.example" and tools._headers == {"X-API-Key": "brdl_k"}


@pytest.mark.parametrize("amount", [0, -1, True, 1.5, "5"])
async def test_pay_validates_amount_before_calling_bridle(amount):
    fake = FakeBridle()
    with pytest.raises(BridleToolError, match="positive integer"):
        await _tools(fake).pay("GDEST", amount)
    assert fake.calls == []


@pytest.mark.parametrize("kwargs", [{"limit": 0}, {"limit": 201}, {"status": "pending"}])
async def test_list_transactions_validates_before_calling_the_relay(kwargs):
    relay = Relay()
    with pytest.raises(BridleToolError):
        await _tools(relay=relay).list_transactions(**kwargs)
    assert relay.requests == []


async def test_read_retries_once_after_502():
    requests = []
    statuses = iter([502, 200])

    def handle(request):
        requests.append(request)
        return httpx.Response(next(statuses), json={"ok": True})

    tools = BridleTools(RELAY, http_factory=lambda: httpx.AsyncClient(base_url=RELAY, transport=httpx.MockTransport(handle)))
    assert await tools.get_spend_summary() == {"ok": True}
    assert len(requests) == 2


async def test_read_retries_once_after_timeout():
    requests = []

    def handle(request):
        requests.append(request)
        if len(requests) == 1:
            raise httpx.ReadTimeout("read timed out", request=request)
        return httpx.Response(200, json={"ok": True})

    tools = BridleTools(RELAY, http_factory=lambda: httpx.AsyncClient(base_url=RELAY, transport=httpx.MockTransport(handle)))
    assert await tools.get_spend_summary() == {"ok": True}
    assert len(requests) == 2


async def test_read_tool_reports_malformed_json_as_tool_error():
    def handle(request):
        return httpx.Response(200, content=b"<html>proxy error</html>", headers={"Content-Type": "text/html"})

    tools = BridleTools(RELAY, http_factory=lambda: httpx.AsyncClient(base_url=RELAY, transport=httpx.MockTransport(handle)))
    with pytest.raises(BridleToolError, match=r"invalid JSON from /transactions/summary \(HTTP 200"):
        await tools.get_spend_summary()


async def test_rejection_says_nothing_was_paid():
    fake = FakeBridle(error=BridleRejected("kill_switch_active", "paused by owner", "t"))
    with pytest.raises(BridleToolError, match=r"kill_switch_active.*Nothing was paid"):
        await _tools(fake).pay("GDEST", 5)


async def test_relay_failure_during_payment_says_the_outcome_is_unknown():
    fake = FakeBridle(error=BridleUpstreamError("relay returned 500"))
    with pytest.raises(BridleToolError, match="may or may not have gone through"):
        await _tools(fake).pay("GDEST", 5)


async def test_unexpected_exceptions_pass_through_unchanged():
    fake = FakeBridle(error=KeyError("boom"))
    with pytest.raises(KeyError):
        await _tools(fake).pay("GDEST", 5)


async def test_run_sync_works_inside_a_running_loop():
    async def answer():
        return 42

    assert run_sync(answer()) == 42  # called from inside this test's event loop


def test_run_sync_works_without_a_loop():
    async def answer():
        return 42

    assert run_sync(answer()) == 42
