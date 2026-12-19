"""
Tests for the transaction log API: filtering, pagination, and the
aggregate summary/stats calculations.
"""

from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import insert

from app.models import PaymentStatus, RejectionReason, Transaction
from tests.conftest import default_policy

pytestmark = pytest.mark.asyncio

DEST_A = "GAAAA0000000000000000000000000000000000000000000000000"
DEST_B = "GBBBB0000000000000000000000000000000000000000000000000"
TOKEN_USDC = "CCW67TSZV3SSS2HXMBQ5JFGCKJNXKZM7UQUWUZPUTHXSTZLEO7SJMI75"
TOKEN_EURC = "CDTKPWPLOURQA2SGTKTUQOWRCBZEORB4BWBOMJ3D3ZTQQSGE5F6WQL37"


async def _seed(session_factory, rows: list[dict]) -> None:
    async with session_factory() as session:
        for row in rows:
            await session.execute(insert(Transaction).values(**row))
        await session.commit()


def _row(
    destination,
    amount,
    status,
    created_at,
    reason=None,
    *,
    token: str = "native",
    tx_id: str | None = None,
) -> dict:
    return dict(
        id=tx_id or f"{destination}-{token}-{created_at.isoformat()}-{amount}",
        destination=destination,
        token=token,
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


async def test_list_transactions_filters_by_token_date_status_and_combinations(client, session_factory):
    base = datetime(2026, 10, 10, 12, 0, 0, tzinfo=timezone.utc)
    t_day1 = base - timedelta(days=2)
    t_day2 = base - timedelta(days=1)
    t_day3 = base

    await _seed(
        session_factory,
        [
            _row(DEST_A, 10.0, PaymentStatus.APPROVED, t_day1, token="native", tx_id="tx-1"),
            _row(
                DEST_A,
                20.0,
                PaymentStatus.REJECTED,
                t_day1,
                RejectionReason.DAILY_CAP_EXCEEDED,
                token=TOKEN_USDC,
                tx_id="tx-2",
            ),
            _row(DEST_A, 30.0, PaymentStatus.APPROVED, t_day2, token=TOKEN_USDC, tx_id="tx-3"),
            _row(
                DEST_B,
                40.0,
                PaymentStatus.REJECTED,
                t_day2,
                RejectionReason.PER_CALL_MAX_EXCEEDED,
                token="native",
                tx_id="tx-4",
            ),
            _row(DEST_B, 50.0, PaymentStatus.APPROVED, t_day3, token=TOKEN_USDC, tx_id="tx-5"),
            _row(DEST_A, 60.0, PaymentStatus.APPROVED, t_day3, token=TOKEN_EURC, tx_id="tx-6"),
        ],
    )

    # Single token filter
    usdc = (await client.get("/transactions", params={"token": TOKEN_USDC})).json()
    assert usdc["total"] == 3
    assert [item["id"] for item in usdc["items"]] == ["tx-5", "tx-3", "tx-2"]

    native = (await client.get("/transactions", params={"token": "native"})).json()
    assert native["total"] == 2
    assert [item["id"] for item in native["items"]] == ["tx-4", "tx-1"]

    # Date range boundaries: start_date is inclusive, end_date is exclusive [t_day2, t_day3)
    window = (
        await client.get(
            "/transactions",
            params={"start_date": t_day2.isoformat(), "end_date": t_day3.isoformat()},
        )
    ).json()
    assert window["total"] == 2
    assert [item["id"] for item in window["items"]] == ["tx-4", "tx-3"]

    # Combined: status + token
    approved_usdc = (await client.get("/transactions", params={"status": "approved", "token": TOKEN_USDC})).json()
    assert approved_usdc["total"] == 2
    assert [item["id"] for item in approved_usdc["items"]] == ["tx-5", "tx-3"]

    # Combined: status + token + date window
    window_usdc = (
        await client.get(
            "/transactions",
            params={
                "status": "approved",
                "token": TOKEN_USDC,
                "start_date": t_day2.isoformat(),
                "end_date": t_day3.isoformat(),
            },
        )
    ).json()
    assert window_usdc["total"] == 1
    assert [item["id"] for item in window_usdc["items"]] == ["tx-3"]

    # All five filters combined: status + destination + token + start_date + end_date
    all_five = (
        await client.get(
            "/transactions",
            params={
                "status": "rejected",
                "destination": DEST_B,
                "token": "native",
                "start_date": t_day2.isoformat(),
                "end_date": (t_day2 + timedelta(seconds=1)).isoformat(),
            },
        )
    ).json()
    assert all_five["total"] == 1
    assert all_five["items"][0]["id"] == "tx-4"

    # Empty result when no row matches the combined criteria
    none_match = (
        await client.get(
            "/transactions",
            params={"status": "rejected", "token": TOKEN_EURC},
        )
    ).json()
    assert none_match == {"items": [], "total": 0, "limit": 50, "offset": 0}


@pytest.mark.parametrize(
    "params",
    [
        {"status": "pending"},
        {"status": "APPROVED"},
        {"start_date": "not-a-timestamp"},
        {"end_date": "2026-13-45T99:00:00Z"},
        {"start_date": "2026-10-12T00:00:00Z", "end_date": "2026-10-10T00:00:00Z"},
        {"token": ""},
        {"token": "   "},
        {"destination": ""},
        {"destination": "   "},
        {"limit": 0},
        {"limit": 201},
        {"offset": -1},
    ],
)
async def test_list_transactions_rejects_invalid_filter_values(client, params):
    response = await client.get("/transactions", params=params)
    assert response.status_code == 422


async def test_stats_rejects_inverted_date_range_and_invalid_bucket(client):
    inverted = await client.get(
        "/transactions/stats",
        params={"start_date": "2026-10-12T00:00:00Z", "end_date": "2026-10-10T00:00:00Z"},
    )
    assert inverted.status_code == 422

    bad_bucket = await client.get("/transactions/stats", params={"bucket": "week"})
    assert bad_bucket.status_code == 422


async def test_list_transactions_ordering_is_stable_across_equal_timestamps_and_pages(client, session_factory):
    same_ts = datetime(2026, 10, 15, 8, 30, 0, tzinfo=timezone.utc)
    older_ts = same_ts - timedelta(minutes=5)
    newer_ts = same_ts + timedelta(minutes=5)

    # Insert tied timestamps out of ID order to ensure deterministic (created_at DESC, id DESC) ordering.
    await _seed(
        session_factory,
        [
            _row(DEST_A, 1.0, PaymentStatus.APPROVED, same_ts, tx_id="tx-b"),
            _row(DEST_A, 2.0, PaymentStatus.APPROVED, same_ts, tx_id="tx-d"),
            _row(DEST_A, 3.0, PaymentStatus.APPROVED, older_ts, tx_id="tx-z"),
            _row(DEST_A, 4.0, PaymentStatus.APPROVED, same_ts, tx_id="tx-a"),
            _row(DEST_A, 5.0, PaymentStatus.APPROVED, newer_ts, tx_id="tx-0"),
            _row(DEST_A, 6.0, PaymentStatus.APPROVED, same_ts, tx_id="tx-c"),
        ],
    )

    expected_order = ["tx-0", "tx-d", "tx-c", "tx-b", "tx-a", "tx-z"]

    # Repeated full reads return the exact same deterministic order.
    first = [item["id"] for item in (await client.get("/transactions")).json()["items"]]
    second = [item["id"] for item in (await client.get("/transactions")).json()["items"]]
    assert first == expected_order
    assert second == expected_order

    # Paginating across the tied timestamps yields zero gaps and zero duplicates.
    paged_ids: list[str] = []
    for offset in (0, 2, 4):
        page = (await client.get("/transactions", params={"limit": 2, "offset": offset})).json()
        assert page["total"] == 6
        paged_ids.extend(item["id"] for item in page["items"])
    assert paged_ids == expected_order
