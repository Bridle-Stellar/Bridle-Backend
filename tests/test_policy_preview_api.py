"""POST /policy/preview: read-only simulation of the contract's preview_spend."""

from dataclasses import dataclass

import pytest

from app.deps import get_soroban_client
from app.main import app
from app.services.soroban_client import SorobanCallError, _SpendOutcome


@dataclass
class PreviewClient:
    outcome: _SpendOutcome | None = None
    error: Exception | None = None
    calls: list[tuple[str, str, str, int]] | None = None

    def __post_init__(self):
        if self.calls is None:
            self.calls = []

    async def preview_spend(self, agent_public_key: str, destination: str, token: str, amount: int) -> _SpendOutcome:
        self.calls.append((agent_public_key, destination, token, amount))
        if self.error is not None:
            raise self.error
        assert self.outcome is not None
        return self.outcome


@pytest.fixture
def preview_client(client):
    fake = PreviewClient()
    app.dependency_overrides[get_soroban_client] = lambda: fake
    return fake


PAYLOAD = {
    "agent_public_key": "GAGENTEXAMPLEPUBLICKEYEXAMPLEPUBLICKEYEXAMPLEPUBLICKEYEXA",
    "destination": "GDESTEXAMPLEPUBLICKEYEXAMPLEPUBLICKEYEXAMPLEPUBLICKEYEXAMP",
    "amount": "1000000",
    "token": "native",
}


async def test_preview_spend_approved(client, preview_client):
    preview_client.outcome = _SpendOutcome(approved=True, spent_today=500_000, remaining_today=9_500_000)

    response = await client.post("/policy/preview", json=PAYLOAD)

    assert response.status_code == 200
    assert response.json() == {
        "outcome": "approved",
        "reason": None,
        "spent_today": 500_000,
        "remaining_today": 9_500_000,
    }
    assert preview_client.calls == [
        (PAYLOAD["agent_public_key"], PAYLOAD["destination"], "native", 1_000_000),
    ]


async def test_preview_spend_rejected_returns_reason(client, preview_client):
    preview_client.outcome = _SpendOutcome(approved=False, reason="ExceedsPerCallMax")

    response = await client.post("/policy/preview", json=PAYLOAD)

    assert response.status_code == 200
    assert response.json() == {
        "outcome": "rejected",
        "reason": "ExceedsPerCallMax",
        "spent_today": None,
        "remaining_today": None,
    }


@pytest.mark.parametrize("bad_amount", ["not-a-number", "0", "-5"])
async def test_preview_spend_rejects_invalid_amount(client, preview_client, bad_amount):
    response = await client.post("/policy/preview", json={**PAYLOAD, "amount": bad_amount})

    assert response.status_code == 422
    assert preview_client.calls == []


async def test_preview_spend_chain_failure_returns_502(client, preview_client):
    preview_client.error = SorobanCallError("preview_spend simulation failed")

    response = await client.post("/policy/preview", json=PAYLOAD)

    assert response.status_code == 502
    assert response.json()["detail"]["error"] == "policy_unavailable"
