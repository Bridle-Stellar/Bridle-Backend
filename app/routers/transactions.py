"""
Read-only transaction log API for the dashboard (Bridle Frontend).

The frontend never talks to Soroban directly — everything it needs about
spend history and current standing comes from these endpoints. Pagination
is plain limit/offset, which is sufficient for a single-agent, single-owner
v1 deployment's data volumes; if that stops being true, switching to
keyset pagination only touches this file.
"""

from __future__ import annotations

import csv
import enum
import io
import json
from collections.abc import AsyncIterator, Sequence
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Path, Query
from fastapi.responses import StreamingResponse
from pydantic import AfterValidator
from sqlalchemy import Select, func, select
from sqlalchemy.ext.asyncio import AsyncSession
from stellar_sdk.strkey import StrKey

from app.database import get_db
from app.deps import get_policy_cache
from app.models import AgentLabel, PaymentStatus, Transaction
from app.schemas import (
    AgentSpend,
    AgentSummaryResponse,
    DestinationSpend,
    SpendSummary,
    StatsBucket,
    StatsResponse,
    TransactionOut,
    TransactionPage,
)
from app.services.policy_cache import PolicyStateCache

router = APIRouter(prefix="/transactions", tags=["transactions"])

MAX_PAGE_SIZE = 200
EXPORT_BATCH_SIZE = 500
EXPORT_COLUMNS = (
    "id",
    "agent",
    "destination",
    "token",
    "amount",
    "status",
    "rejection_reason",
    "detail",
    "payment_tx_hash",
    "contract_tx_hash",
    "source",
    "created_at",
)
_CSV_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")


def _validate_stellar_address(value: str) -> str:
    if not (StrKey.is_valid_ed25519_public_key(value) or StrKey.is_valid_contract(value)):
        raise ValueError("Must be a valid Stellar address (G... or C...).")
    return value


StellarAddress = Annotated[str, AfterValidator(_validate_stellar_address)]


@router.get(
    "",
    response_model=TransactionPage,
    summary="List transactions",
    description="Paginated transaction log, newest first, with optional filtering by date range, status, destination, and agent.",
)
async def list_transactions(
    db: AsyncSession = Depends(get_db),
    status: PaymentStatus | None = Query(default=None, description="Filter to only approved or only rejected."),
    destination: str | None = Query(default=None, description="Filter to a single destination address."),
    agent: StellarAddress | None = Query(default=None, description="Filter to a single agent Stellar address (G... or C...)."),
    start_date: datetime | None = Query(default=None, description="Inclusive lower bound on created_at (ISO 8601)."),
    end_date: datetime | None = Query(default=None, description="Exclusive upper bound on created_at (ISO 8601)."),
    limit: int = Query(default=50, ge=1, le=MAX_PAGE_SIZE),
    offset: int = Query(default=0, ge=0),
) -> TransactionPage:
    filters = _build_filters(status, destination, start_date, end_date, agent=agent)

    count_stmt = select(func.count()).select_from(Transaction).where(*filters)
    total = (await db.execute(count_stmt)).scalar_one()

    stmt = select(Transaction).where(*filters).order_by(Transaction.created_at.desc()).limit(limit).offset(offset)
    rows = (await db.execute(stmt)).scalars().all()
    labels = await _labels_for_transactions(db, rows)

    return TransactionPage(
        items=[_transaction_out(row, labels.get(row.agent)) for row in rows],
        total=total,
        limit=limit,
        offset=offset,
    )


@router.get(
    "/summary",
    response_model=SpendSummary,
    summary="Current period spend summary",
    description="Total spent, remaining budget, and cap for the current daily period, from live on-chain policy.",
)
async def spend_summary(
    db: AsyncSession = Depends(get_db),
    cache: PolicyStateCache = Depends(get_policy_cache),
) -> SpendSummary:
    policy = await cache.get()
    period_start, period_end = _current_utc_day()

    # spent_today/daily_cap come straight from the contract's
    # get_spend_status()/get_policy() — the chain is authoritative here,
    # same as everywhere else in this backend.
    total_spent = policy.spent_today
    remaining = max(policy.daily_cap - policy.spent_today, 0)

    return SpendSummary(
        period_start=period_start,
        period_end=period_end,
        token=policy.token,
        total_spent=str(total_spent),
        cap=str(policy.daily_cap),
        remaining=str(remaining),
    )


@router.get(
    "/summary/by-agent",
    response_model=AgentSummaryResponse,
    summary="Per-agent spend summary",
    description="Total spent and payment count per agent over a date range, only counting approved transactions.",
)
async def summary_by_agent(
    db: AsyncSession = Depends(get_db),
    start_date: datetime | None = Query(default=None, description="Inclusive lower bound on created_at (ISO 8601)."),
    end_date: datetime | None = Query(default=None, description="Exclusive upper bound on created_at (ISO 8601)."),
) -> AgentSummaryResponse:
    filters = _build_filters(PaymentStatus.APPROVED, None, start_date, end_date)

    stmt = (
        select(
            Transaction.agent,
            func.sum(Transaction.amount).label("total"),
            func.count().label("payment_count"),
        )
        .where(*filters)
        .group_by(Transaction.agent)
        .order_by(func.sum(Transaction.amount).desc())
    )
    rows = (await db.execute(stmt)).all()
    by_agent = [AgentSpend(agent=row.agent, total_spent=float(row.total), payment_count=row.payment_count) for row in rows]

    return AgentSummaryResponse(by_agent=by_agent)


@router.get(
    "/stats",
    response_model=StatsResponse,
    summary="Aggregate stats",
    description="Spend broken down by destination, plus approval/rejection counts bucketed over time.",
)
async def stats(
    db: AsyncSession = Depends(get_db),
    start_date: datetime | None = Query(default=None, description="Inclusive lower bound on created_at (ISO 8601).", examples=["2026-10-08T00:00:00Z"]),
    end_date: datetime | None = Query(default=None, description="Exclusive upper bound on created_at (ISO 8601).", examples=["2026-10-09T00:00:00Z"]),
    bucket: str = Query(default="day", pattern="^(hour|day)$", description="Time bucket granularity (`hour` or `day`).", examples=["day"]),
) -> StatsResponse:
    filters = _build_filters(None, None, start_date, end_date)

    by_dest_stmt = (
        select(
            Transaction.destination,
            func.sum(Transaction.amount).label("total"),
            func.count().label("payment_count"),
        )
        .where(*filters, Transaction.status == PaymentStatus.APPROVED)
        .group_by(Transaction.destination)
        .order_by(func.sum(Transaction.amount).desc())
    )
    by_dest_rows = (await db.execute(by_dest_stmt)).all()
    by_destination = [
        DestinationSpend(destination=row.destination, total_spent=str(int(row.total)), payment_count=row.payment_count)
        for row in by_dest_rows
    ]

    rows = (await db.execute(select(Transaction).where(*filters))).scalars().all()
    over_time = _bucket_by_time(rows, bucket)

    return StatsResponse(by_destination=by_destination, over_time=over_time)


@router.get(
    "/export",
    summary="Export transactions",
    description="Stream all matching transactions as CSV or JSON without loading all rows into memory.",
    responses={
        200: {
            "description": "Streamed CSV or JSON export.",
            "content": {
                "text/csv": {},
                "application/json": {},
            },
        }
    },
)
async def export_transactions(
    db: AsyncSession = Depends(get_db),
    format: Literal["csv", "json"] = Query(default="csv", description="Export format: 'csv' or 'json'."),
    status: PaymentStatus | None = Query(default=None, description="Filter to only approved or only rejected."),
    destination: str | None = Query(default=None, description="Filter to a single destination address."),
    start_date: datetime | None = Query(default=None, description="Inclusive lower bound on created_at (ISO 8601)."),
    end_date: datetime | None = Query(default=None, description="Exclusive upper bound on created_at (ISO 8601)."),
) -> StreamingResponse:
    filters = _build_filters(status, destination, start_date, end_date)
    stmt = select(Transaction).where(*filters).order_by(Transaction.created_at.desc()).execution_options(yield_per=EXPORT_BATCH_SIZE)

    if format == "json":
        return StreamingResponse(
            _stream_json(db, stmt),
            media_type="application/json",
            headers={"Content-Disposition": 'attachment; filename="transactions.json"'},
        )

    return StreamingResponse(
        _stream_csv(db, stmt),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="transactions.csv"'},
    )


@router.get(
    "/{transaction_id}",
    response_model=TransactionOut,
    summary="Get a single transaction",
    description="Fetches a single logged payment attempt by its transaction ID.",
    responses={404: {"description": "No transaction with that ID."}},
)
async def get_transaction(
    transaction_id: str = Path(description="Transaction log identifier.", examples=["tx_01J9Z8K7M6N5P4Q3R2S1T0V9WX"]),
    db: AsyncSession = Depends(get_db),
) -> TransactionOut:
    tx = await db.get(Transaction, transaction_id)
    if tx is None:
        raise HTTPException(status_code=404, detail="Transaction not found")
    label = await db.get(AgentLabel, tx.agent) if tx.agent is not None else None
    return _transaction_out(tx, label.label if label is not None else None)


# -- helpers -------------------------------------------------------------------


async def _labels_for_transactions(db: AsyncSession, rows: Sequence[Transaction]) -> dict[str, str]:
    agents = {row.agent for row in rows if row.agent is not None}
    if not agents:
        return {}
    result = await db.execute(select(AgentLabel).where(AgentLabel.agent.in_(agents)))
    return {label.agent: label.label for label in result.scalars()}


def _transaction_out(tx: Transaction, agent_label: str | None) -> TransactionOut:
    return TransactionOut.model_validate(tx).model_copy(update={"agent_label": agent_label})


def _build_filters(status, destination, start_date, end_date) -> list:
    filters = []
    if status is not None:
        filters.append(Transaction.status == status)
    if destination is not None:
        filters.append(Transaction.destination == destination)
    if agent is not None:
        filters.append(Transaction.agent == agent)
    if start_date is not None:
        filters.append(Transaction.created_at >= start_date)
    if end_date is not None:
        filters.append(Transaction.created_at < end_date)
    return filters


def _current_utc_day() -> tuple[datetime, datetime]:
    now = datetime.now(timezone.utc)
    start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    return start, start + timedelta(days=1)


def _bucket_by_time(rows: Sequence[Transaction], bucket: str) -> list[StatsBucket]:
    buckets: dict[datetime, dict[str, int]] = {}
    for tx in rows:
        key = _floor_to_bucket(tx.created_at, bucket)
        entry = buckets.setdefault(key, {"approved_count": 0, "rejected_count": 0, "approved_amount": 0})
        if tx.status == PaymentStatus.APPROVED:
            entry["approved_count"] += 1
            entry["approved_amount"] += int(tx.amount)
        else:
            entry["rejected_count"] += 1

    return [
        StatsBucket(
            period_start=key,
            approved_count=int(entry["approved_count"]),
            rejected_count=int(entry["rejected_count"]),
            approved_amount=str(entry["approved_amount"]),
        )
        for key, entry in sorted(buckets.items())
    ]


def _floor_to_bucket(dt: datetime, bucket: str) -> datetime:
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    if bucket == "hour":
        return dt.replace(minute=0, second=0, microsecond=0)
    return dt.replace(hour=0, minute=0, second=0, microsecond=0)


def _format_amount(amount: float) -> str:
    return format(Decimal(str(amount)), "f")


def _enum_value(val: enum.Enum | str | None) -> str | None:
    if val is None:
        return None
    return str(val.value) if isinstance(val, enum.Enum) else val


def _escape_csv_cell(value: str | None) -> str:
    if value is None:
        return ""
    if value.startswith(_CSV_FORMULA_PREFIXES):
        return f"'{value}"
    return value


def _transaction_to_dict(tx: Transaction) -> dict[str, str | None]:
    created_at = tx.created_at if tx.created_at.tzinfo is not None else tx.created_at.replace(tzinfo=timezone.utc)
    return {
        "id": tx.id,
        "agent": tx.agent,
        "destination": tx.destination,
        "token": tx.token,
        "amount": _format_amount(tx.amount),
        "status": _enum_value(tx.status),
        "rejection_reason": _enum_value(tx.rejection_reason),
        "detail": tx.detail,
        "payment_tx_hash": tx.payment_tx_hash,
        "contract_tx_hash": tx.contract_tx_hash,
        "source": tx.source,
        "created_at": created_at.isoformat(),
    }


async def _stream_transactions(db: AsyncSession, stmt: Select[Transaction]) -> AsyncIterator[Transaction]:
    result = await db.stream_scalars(stmt)
    try:
        async for partition in result.partitions(EXPORT_BATCH_SIZE):
            for tx in partition:
                yield tx
    finally:
        await result.close()


async def _stream_csv(db: AsyncSession, stmt: Select[Transaction]) -> AsyncIterator[str]:
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow(EXPORT_COLUMNS)
    yield buf.getvalue()
    buf.seek(0)
    buf.truncate(0)

    async for tx in _stream_transactions(db, stmt):
        row = _transaction_to_dict(tx)
        writer.writerow([_escape_csv_cell(row[col]) for col in EXPORT_COLUMNS])
        yield buf.getvalue()
        buf.seek(0)
        buf.truncate(0)


async def _stream_json(db: AsyncSession, stmt: Select[Transaction]) -> AsyncIterator[str]:
    yield "["
    first = True
    async for tx in _stream_transactions(db, stmt):
        prefix = "" if first else ","
        first = False
        yield prefix + json.dumps(_transaction_to_dict(tx))
    yield "]"
