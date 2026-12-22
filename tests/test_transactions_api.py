"""
Tests for the transaction log API: filtering, pagination, and the
aggregate summary/stats calculations.
"""

import csv
import io
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import insert

from app.models import PaymentStatus, RejectionReason, Transaction
from tests.conftest import default_policy

pytestmark = pytest.mark.asyncio

DEST_A = "GAAAA0000000000000000000000000000000000000000000000000"
DEST_B = "GBBBB0000000000000000000000000000000000000000000000000"


async def _seed(session_factory, rows: list[dict]) -> None:
    async with session_factory() as session:
        for row in rows:
            await session.execute(insert(Transaction).values(**row))
        await session.commit()


def _row(destination, amount, status, created_at, reason=None) -> dict:
    return dict(
        id=f"{destination}-{created_at.isoformat()}-{amount}",
        destination=destination,
        token="native",
        amount=amount,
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
    assert by_dest[DEST_A]["total_spent"] == 15.0
    assert by_dest[DEST_A]["payment_count"] == 2
    assert by_dest[DEST_B]["total_spent"] == 1.0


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
    assert today_bucket["approved_amount"] == 10.0


async def test_summary_reflects_live_policy_state(client, fake_client):
    fake_client.policy = default_policy(spent_today=3_000_000, daily_cap=10_000_000)

    result = (await client.get("/transactions/summary")).json()
    assert result["total_spent"] == 3_000_000
    assert result["cap"] == 10_000_000
    assert result["remaining"] == 7_000_000


async def test_get_single_transaction_not_found(client):
    response = await client.get("/transactions/does-not-exist")
    assert response.status_code == 404


async def test_export_csv_with_filters_and_exact_amounts(client, session_factory):
    now = datetime.now(timezone.utc)
    older = now - timedelta(hours=2)
    await _seed(
        session_factory,
        [
            _row(DEST_A, 1e-7, PaymentStatus.APPROVED, now),
            _row(DEST_A, 2.5, PaymentStatus.REJECTED, older, RejectionReason.PER_CALL_MAX_EXCEEDED),
            _row(DEST_B, 1e16, PaymentStatus.APPROVED, older),
        ],
    )

    resp = await client.get("/transactions/export", params={"format": "csv", "destination": DEST_A})
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("text/csv")
    assert 'filename="transactions.csv"' in resp.headers["content-disposition"]

    rows = list(csv.DictReader(io.StringIO(resp.text)))
    assert len(rows) == 2
    # Newest first
    assert rows[0]["amount"] == "0.0000001"
    assert rows[0]["status"] == "approved"
    assert rows[1]["amount"] == "2.5"
    assert rows[1]["status"] == "rejected"
    assert rows[1]["rejection_reason"] == "per_call_max_exceeded"

    # Large number in DEST_B is also formatted without scientific notation
    resp_b = await client.get("/transactions/export", params={"format": "csv", "destination": DEST_B})
    rows_b = list(csv.DictReader(io.StringIO(resp_b.text)))
    assert rows_b[0]["amount"] == "10000000000000000"


async def test_export_csv_escapes_formula_injection(client, session_factory):
    now = datetime.now(timezone.utc)
    payloads = ["=CMD|'/C calc'!A0", "+1+1", "-1+1", "@SUM(1+1)", "\tcmd", "\rcmd"]
    rows = []
    for i, payload in enumerate(payloads):
        row = _row(DEST_A, float(i + 1), PaymentStatus.APPROVED, now - timedelta(seconds=i))
        row["detail"] = payload
        rows.append(row)
    await _seed(session_factory, rows)

    resp = await client.get("/transactions/export", params={"format": "csv"})
    assert resp.status_code == 200
    parsed = list(csv.DictReader(io.StringIO(resp.text)))
    assert [r["detail"] for r in parsed] == [f"'{p}" for p in payloads]


async def test_export_json_with_filters_and_exact_amounts(client, session_factory):
    now = datetime.now(timezone.utc)
    old = now - timedelta(days=2)
    await _seed(
        session_factory,
        [
            {**_row(DEST_A, 1e-7, PaymentStatus.APPROVED, now), "detail": "=1+1"},
            _row(DEST_B, 5.0, PaymentStatus.APPROVED, old),
        ],
    )

    cutoff = (now - timedelta(days=1)).isoformat()
    resp = await client.get("/transactions/export", params={"format": "json", "start_date": cutoff})
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("application/json")
    assert 'filename="transactions.json"' in resp.headers["content-disposition"]

    data = resp.json()
    assert len(data) == 1
    assert isinstance(data[0]["amount"], str)
    assert data[0]["amount"] == "0.0000001"
    # Formula-injection escaping applies to CSV, not JSON
    assert data[0]["detail"] == "=1+1"


async def test_export_empty_results_and_invalid_format(client):
    csv_resp = await client.get("/transactions/export", params={"format": "csv"})
    assert csv_resp.status_code == 200
    assert list(csv.DictReader(io.StringIO(csv_resp.text))) == []

    json_resp = await client.get("/transactions/export", params={"format": "json"})
    assert json_resp.status_code == 200
    assert json_resp.json() == []

    bad_resp = await client.get("/transactions/export", params={"format": "xml"})
    assert bad_resp.status_code == 422


async def test_export_streams_across_batches(client, session_factory, monkeypatch):
    from sqlalchemy.ext.asyncio import AsyncSession

    from app.routers import transactions as tx_router

    monkeypatch.setattr(tx_router, "EXPORT_BATCH_SIZE", 2)
    stream_calls: list[int | None] = []
    orig_stream_scalars = AsyncSession.stream_scalars

    async def spy_stream_scalars(self, statement, *args, **kwargs):
        stream_calls.append(statement.get_execution_options().get("yield_per"))
        return await orig_stream_scalars(self, statement, *args, **kwargs)

    monkeypatch.setattr(AsyncSession, "stream_scalars", spy_stream_scalars)

    now = datetime.now(timezone.utc)
    await _seed(
        session_factory,
        [_row(DEST_A, float(i + 1), PaymentStatus.APPROVED, now - timedelta(seconds=i)) for i in range(5)],
    )

    resp = await client.get("/transactions/export", params={"format": "json"})
    assert resp.status_code == 200
    assert stream_calls == [2]

    data = resp.json()
    assert len(data) == 5
    assert [item["amount"] for item in data] == ["1.0", "2.0", "3.0", "4.0", "5.0"]
