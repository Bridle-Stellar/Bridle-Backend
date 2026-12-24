"""
Tests for the transaction log API: filtering, pagination, and the
aggregate summary/stats calculations.
"""

import csv
import io
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import insert
from stellar_sdk import Keypair

from app.models import AgentLabel, PaymentStatus, RejectionReason, Transaction
from tests.conftest import default_policy

pytestmark = pytest.mark.asyncio

DEST_A = "GAAAA0000000000000000000000000000000000000000000000000"
DEST_B = "GBBBB0000000000000000000000000000000000000000000000000"
AGENT_A = Keypair.random().public_key
AGENT_B = Keypair.random().public_key


async def _seed(session_factory, rows: list[dict]) -> None:
    async with session_factory() as session:
        for row in rows:
            await session.execute(insert(Transaction).values(**row))
        await session.commit()


def _row(destination, amount, status, created_at, reason=None, agent=None) -> dict:
    return dict(
        id=f"{destination}-{agent}-{created_at.isoformat()}-{amount}",
        agent=agent,
        destination=destination,
        token="native",
        amount=int(amount),
        status=status,
        rejection_reason=reason,
        detail=None,
        payment_tx_hash=None,
        contract_tx_hash=None,
        source="relay",
        created_at=created_at,
    )


async def test_list_transactions_pagination(client, session_factory):
    now = datetime.now(timezone.utc)
    rows = [_row(DEST_A, 1.0, PaymentStatus.APPROVED, now - timedelta(minutes=i)) for i in range(5)]
    await _seed(session_factory, rows)

    page1 = (await client.get("/transactions", params={"limit": 2, "offset": 0})).json()
    assert page1["total"] == 5
    assert len(page1["items"]) == 2

    page2 = (await client.get("/transactions", params={"limit": 2, "offset": 2})).json()
    assert len(page2["items"]) == 2
    assert page1["items"][0]["id"] != page2["items"][0]["id"]


async def test_transaction_responses_include_optional_agent_label(client, session_factory):
    now = datetime.now(timezone.utc)
    row = _row(DEST_A, 1.0, PaymentStatus.APPROVED, now)
    row["agent"] = "GAGENT"
    await _seed(session_factory, [row])
    async with session_factory() as session:
        session.add(AgentLabel(agent="GAGENT", label="Research bot"))
        await session.commit()

    listed = (await client.get("/transactions")).json()["items"][0]
    single = (await client.get(f"/transactions/{row['id']}")).json()

    assert listed["agent_label"] == "Research bot"
    assert single["agent_label"] == "Research bot"


async def test_transaction_without_agent_label_returns_null(client, session_factory):
    now = datetime.now(timezone.utc)
    row = _row(DEST_A, 1.0, PaymentStatus.APPROVED, now)
    await _seed(session_factory, [row])

    response = await client.get("/transactions")

    assert response.json()["items"][0]["agent_label"] is None


async def test_list_transactions_filters_by_status_and_destination(client, session_factory):
    now = datetime.now(timezone.utc)
    await _seed(
        session_factory,
        [
            _row(DEST_A, 1.0, PaymentStatus.APPROVED, now),
            _row(DEST_A, 2.0, PaymentStatus.REJECTED, now, RejectionReason.PER_CALL_MAX_EXCEEDED),
            _row(DEST_B, 3.0, PaymentStatus.APPROVED, now),
        ],
    )

    approved_only = (await client.get("/transactions", params={"status": "approved"})).json()
    assert approved_only["total"] == 2

    dest_a_only = (await client.get("/transactions", params={"destination": DEST_A})).json()
    assert dest_a_only["total"] == 2

    both = (await client.get("/transactions", params={"status": "rejected", "destination": DEST_A})).json()
    assert both["total"] == 1
    assert both["items"][0]["rejection_reason"] == "per_call_max_exceeded"


async def test_list_transactions_filters_by_date_range(client, session_factory):
    old = datetime.now(timezone.utc) - timedelta(days=2)
    recent = datetime.now(timezone.utc)
    await _seed(session_factory, [_row(DEST_A, 1.0, PaymentStatus.APPROVED, old), _row(DEST_A, 1.0, PaymentStatus.APPROVED, recent)])

    cutoff = (datetime.now(timezone.utc) - timedelta(days=1)).isoformat()
    result = (await client.get("/transactions", params={"start_date": cutoff})).json()
    assert result["total"] == 1


async def test_stats_by_destination_sums_only_approved(client, session_factory):
    now = datetime.now(timezone.utc)
    await _seed(
        session_factory,
        [
            _row(DEST_A, 10.0, PaymentStatus.APPROVED, now),
            _row(DEST_A, 5.0, PaymentStatus.APPROVED, now),
            _row(DEST_A, 999.0, PaymentStatus.REJECTED, now, RejectionReason.DAILY_CAP_EXCEEDED),
            _row(DEST_B, 1.0, PaymentStatus.APPROVED, now),
        ],
    )

    result = (await client.get("/transactions/stats")).json()
    by_dest = {row["destination"]: row for row in result["by_destination"]}
    assert by_dest[DEST_A]["total_spent"] == "15"
    assert by_dest[DEST_A]["payment_count"] == 2
    assert by_dest[DEST_B]["total_spent"] == "1"


async def test_stats_over_time_buckets_by_day(client, session_factory):
    now = datetime.now(timezone.utc)
    yesterday = now - timedelta(days=1)
    await _seed(
        session_factory,
        [
            _row(DEST_A, 10.0, PaymentStatus.APPROVED, now),
            _row(DEST_A, 5.0, PaymentStatus.REJECTED, now, RejectionReason.DAILY_CAP_EXCEEDED),
            _row(DEST_A, 1.0, PaymentStatus.APPROVED, yesterday),
        ],
    )

    result = (await client.get("/transactions/stats")).json()
    assert len(result["over_time"]) == 2
    today_bucket = max(result["over_time"], key=lambda b: b["period_start"])
    assert today_bucket["approved_count"] == 1
    assert today_bucket["rejected_count"] == 1
    assert today_bucket["approved_amount"] == "10"


async def test_summary_reflects_live_policy_state(client, fake_client):
    fake_client.policy = default_policy(spent_today=3_000_000, daily_cap=10_000_000)

    result = (await client.get("/transactions/summary")).json()
    assert result["total_spent"] == "3000000"
    assert result["cap"] == "10000000"
    assert result["remaining"] == "7000000"


async def test_amounts_preserve_precision_above_2_53(client, session_factory):
    """Regression for #73: float loses integer precision above 2^53."""
    big = 9_007_199_254_740_993  # 2**53 + 1, not exactly representable as float
    now = datetime.now(timezone.utc)
    await _seed(session_factory, [_row(DEST_A, big, PaymentStatus.APPROVED, now)])

    listed = (await client.get("/transactions")).json()
    assert listed["items"][0]["amount"] == str(big)

    stats = (await client.get("/transactions/stats")).json()
    assert stats["by_destination"][0]["total_spent"] == str(big)
    assert stats["over_time"][0]["approved_amount"] == str(big)


async def test_get_single_transaction_not_found(client):
    response = await client.get("/transactions/does-not-exist")
    assert response.status_code == 404


@pytest.mark.parametrize(
    "limit,offset,expected_status",
    [
        (0, 0, 422),  # limit=0 is invalid
        (-1, 0, 422),  # negative limit is invalid
        (201, 0, 422),  # limit > MAX_PAGE_SIZE is invalid
        (50, -1, 422),  # negative offset is invalid
    ],
)
async def test_pagination_validation_errors(limit, offset, expected_status, client):
    """Invalid pagination parameters should return 422 validation errors."""
    response = await client.get("/transactions", params={"limit": limit, "offset": offset})
    assert response.status_code == expected_status
    assert response.json()["detail"] is not None  # Pydantic validation error detail


async def test_limit_zero_returns_empty(client, session_factory):
    """limit=0 is invalid (422), but we test it separately to verify Pydantic validation."""
    now = datetime.now(timezone.utc)
    await _seed(session_factory, [_row(DEST_A, 1.0, PaymentStatus.APPROVED, now)])

    response = await client.get("/transactions", params={"limit": 0, "offset": 0})
    assert response.status_code == 422


async def test_offset_past_end_returns_empty(client, session_factory):
    """An offset beyond the total results should return empty items but correct total."""
    now = datetime.now(timezone.utc)
    await _seed(session_factory, [_row(DEST_A, 1.0, PaymentStatus.APPROVED, now), _row(DEST_B, 2.0, PaymentStatus.APPROVED, now)])

    response = (await client.get("/transactions", params={"limit": 10, "offset": 100})).json()
    assert response["total"] == 2
    assert response["items"] == []
    assert response["limit"] == 10
    assert response["offset"] == 100


async def test_empty_database_returns_empty_list(client):
    """Querying an empty database should return zero total and empty items."""
    response = (await client.get("/transactions", params={"limit": 10, "offset": 0})).json()
    assert response["total"] == 0
    assert response["items"] == []
    assert response["limit"] == 10
    assert response["offset"] == 0


async def test_empty_database_stats(client):
    """Stats on empty database should return zero counts and empty lists."""
    result = (await client.get("/transactions/stats")).json()
    assert result["by_destination"] == []
    assert result["over_time"] == []
