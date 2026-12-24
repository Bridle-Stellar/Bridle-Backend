"""
Regression tests: SQL injection strings in query parameters are harmless.

The parameters under test are read from the app's OpenAPI schema, so a new
one fails `test_every_query_parameter_is_covered` until it is added here.
"""

from datetime import datetime, timezone

import pytest
from sqlalchemy import insert, select

from app.main import app
from app.models import PaymentStatus, Transaction

DEST_A = "GAAAA0000000000000000000000000000000000000000000000000"
DEST_B = "GBBBB0000000000000000000000000000000000000000000000000"

# Every query parameter, with a value it accepts. Payloads are sent on their
# own and appended to this value, which is how a real injection would look.
VALID_VALUES = {
    ("/policy", "fresh"): "true",
    ("/transactions", "status"): "approved",
    ("/transactions", "destination"): DEST_A,
    ("/transactions", "start_date"): "2026-01-01T00:00:00Z",
    ("/transactions", "end_date"): "2026-01-01T00:00:00Z",
    ("/transactions", "limit"): "50",
    ("/transactions", "offset"): "0",
    ("/transactions/stats", "start_date"): "2026-01-01T00:00:00Z",
    ("/transactions/stats", "end_date"): "2026-01-01T00:00:00Z",
    ("/transactions/stats", "bucket"): "day",
}

# Parameters that accept any string, so the payload reaches the database as a
# bound value. All others are typed and must reject the payload with a 422.
FREE_TEXT = {("/transactions", "destination")}

PAYLOADS = [
    "' OR '1'='1",
    "' OR 1=1 --",
    '" OR ""="',
    " OR 1=1",
    "' --",
    "'; DROP TABLE transactions; --",
    "; DELETE FROM transactions",
    "' UNION SELECT * FROM transactions --",
]


@pytest.fixture
async def seeded(session_factory) -> list[tuple]:
    """Two transactions; returns the table's contents for later comparison."""
    async with session_factory() as session:
        for tx_id, destination in (("tx-a", DEST_A), ("tx-b", DEST_B)):
            await session.execute(_insert(tx_id, destination))
        await session.commit()
    return await _table_contents(session_factory)


def _insert(tx_id: str, destination: str):
    return insert(Transaction).values(
        id=tx_id,
        destination=destination,
        token="native",
        amount=1.0,
        status=PaymentStatus.APPROVED,
        source="relay",
        created_at=datetime(2026, 6, 1, tzinfo=timezone.utc),
    )


async def _table_contents(session_factory) -> list[tuple]:
    async with session_factory() as session:
        rows = await session.execute(select(*Transaction.__table__.columns).order_by(Transaction.id))
        return [tuple(row) for row in rows]


def test_every_query_parameter_is_covered():
    declared = {
        (path, parameter["name"])
        for path, operations in app.openapi()["paths"].items()
        for operation in operations.values()
        for parameter in operation.get("parameters", [])
        if parameter["in"] == "query"
    }
    assert declared == set(VALID_VALUES)


@pytest.mark.parametrize("payload", PAYLOADS)
@pytest.mark.parametrize(("path", "name"), VALID_VALUES)
async def test_injection_string_in_query_parameter_is_harmless(client, session_factory, seeded, path, name, payload):
    valid = VALID_VALUES[path, name]
    # Without this, a 422 or an empty page below could have another cause.
    assert (await client.get(path, params={name: valid})).status_code == 200

    for value in (payload, valid + payload):
        response = await client.get(path, params={name: value})
        if (path, name) in FREE_TEXT:
            assert response.status_code == 200, value
            assert response.json()["total"] == 0, value
            assert response.json()["items"] == [], value
        else:
            assert response.status_code == 422, value

    assert await _table_contents(session_factory) == seeded


@pytest.mark.parametrize("payload", PAYLOADS)
async def test_injection_string_in_destination_is_matched_literally(client, session_factory, seeded, payload):
    async with session_factory() as session:
        await session.execute(_insert("tx-literal", payload))
        await session.commit()

    result = (await client.get("/transactions", params={"destination": payload})).json()

    assert [item["id"] for item in result["items"]] == ["tx-literal"]
