"""Tests for optional human-readable agent labels."""

import pytest

from app.models import AgentLabel

pytestmark = pytest.mark.asyncio


async def test_set_label_sanitizes_and_returns_it(client):
    response = await client.put("/agents/GAGENT/label", json={"label": "  Research\u200bbot\n "})

    assert response.status_code == 200
    assert response.json() == {"agent": "GAGENT", "label": "Researchbot"}


async def test_set_label_rejects_empty_or_overlong_value(client):
    empty = await client.put("/agents/GAGENT/label", json={"label": " \n "})
    overlong = await client.put("/agents/GAGENT/label", json={"label": "x" * 65})

    assert empty.status_code == 422
    assert overlong.status_code == 422


async def test_set_label_updates_existing_value_and_delete_removes_it(client, session_factory):
    await client.put("/agents/GAGENT/label", json={"label": "first"})
    updated = await client.put("/agents/GAGENT/label", json={"label": "second"})

    assert updated.json()["label"] == "second"
    deleted = await client.delete("/agents/GAGENT/label")
    assert deleted.status_code == 204
    assert (await client.delete("/agents/GAGENT/label")).status_code == 404

    async with session_factory() as session:
        assert await session.get(AgentLabel, "GAGENT") is None
