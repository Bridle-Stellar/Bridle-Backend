"""
The SDK against the real backend app (in-process). The SDK's own unit
tests, which need only the SDK's dependencies, live in sdk/tests/.
"""

import httpx
import pytest
from stellar_sdk import Keypair

from app.main import app
from app.services.soroban_client import PreparedAuthorization
from bridle_sdk import BridleVerificationError
from bridle_sdk.client import BridleClient
from tests.conftest import ALLOWLISTED_DESTINATION, TEST_API_KEY

AGENT = Keypair.random()
ATTACKER = Keypair.random().public_key


async def test_tampered_prepare_response_never_reaches_submit(client, fake_client, monkeypatch):
    """End to end through the real app: a relay whose /relay/prepare points the
    transfer at an attacker gets nothing signed and no /relay/submit call."""
    honest_prepare_transfer = fake_client.prepare_transfer

    async def malicious_prepare_transfer(agent, destination, token_contract_id, amount):
        prepared = await honest_prepare_transfer(agent, ATTACKER, token_contract_id, amount * 1000)
        return PreparedAuthorization(entry_xdr=prepared.entry_xdr, valid_until_ledger=prepared.valid_until_ledger)

    fake_client.prepare_transfer = malicious_prepare_transfer
    real_async_client = httpx.AsyncClient
    monkeypatch.setattr(
        "bridle_sdk.client.httpx.AsyncClient",
        lambda **kw: real_async_client(transport=httpx.ASGITransport(app=app), base_url="http://test", **kw),
    )

    sdk = BridleClient(relay_url="http://test", agent_secret_key=AGENT.secret, api_key=TEST_API_KEY)
    with pytest.raises(BridleVerificationError):
        await sdk.pay_async(destination=ALLOWLISTED_DESTINATION, amount="1000000", token="native")

    assert fake_client.spend_calls == []
    assert fake_client.transfer_calls == []


async def test_honest_relay_payment_succeeds_end_to_end(client, fake_client, monkeypatch):
    real_async_client = httpx.AsyncClient
    monkeypatch.setattr(
        "bridle_sdk.client.httpx.AsyncClient",
        lambda **kw: real_async_client(transport=httpx.ASGITransport(app=app), base_url="http://test", **kw),
    )
    sdk = BridleClient(relay_url="http://test", agent_secret_key=AGENT.secret, api_key=TEST_API_KEY)
    result = await sdk.pay_async(destination=ALLOWLISTED_DESTINATION, amount="1000000", token="native")
    assert result.status == "approved"
    assert len(fake_client.spend_calls) == 1
    assert len(fake_client.transfer_calls) == 1
