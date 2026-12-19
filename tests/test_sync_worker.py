"""
Sync worker ingestion, backoff on RPC failures, and recovery behavior, fed
with real spend events from Bridle-Contract's testnet deployment
(tests/fixtures/testnet_interface.py) decoded through the same path
fetch_new_events uses.
"""

import asyncio
import logging
from contextlib import asynccontextmanager

from sqlalchemy import select

from app.models import ContractEvent, PaymentStatus, RejectionReason, SyncCursor, Transaction
from app.services.soroban_client import CONTRACT_REJECT_REASONS, SorobanCallError, decode_raw_event
from app.services.sync_worker import CONTRACT_REASON_TO_REJECTION, SyncWorker, _ingest_event
from tests.conftest import make_settings
from tests.fixtures import testnet_interface as real


async def _ingest(session_factory, *raw_events):
    async with session_factory() as db:
        for raw in raw_events:
            await _ingest_event(db, decode_raw_event(*raw))
        await db.commit()
    async with session_factory() as db:
        txs = (await db.execute(select(Transaction).order_by(Transaction.contract_tx_hash))).scalars().all()
        events = (await db.execute(select(ContractEvent))).scalars().all()
    return txs, events


def _make_session_provider(session_factory):
    @asynccontextmanager
    async def provider():
        async with session_factory() as session:
            yield session

    return provider


async def test_backfills_approved_spend(session_factory):
    txs, events = await _ingest(session_factory, real.EVENT_SPEND_APPROVED)

    assert len(events) == 1
    [tx] = txs
    assert tx.status == PaymentStatus.APPROVED
    assert tx.agent == real.AGENT
    assert tx.destination == real.MERCHANT
    assert tx.token == real.TOKEN
    assert tx.amount == 500_000_000
    assert tx.rejection_reason is None
    assert tx.contract_tx_hash == real.EVENT_SPEND_APPROVED[1]
    assert tx.source == "sync"


async def test_backfills_rejected_spends_with_mapped_reason(session_factory):
    txs, _ = await _ingest(session_factory, real.EVENT_SPEND_REJECTED_PER_CALL, real.EVENT_SPEND_REJECTED_KILL_SWITCH)

    by_hash = {tx.contract_tx_hash: tx for tx in txs}
    per_call = by_hash[real.EVENT_SPEND_REJECTED_PER_CALL[1]]
    killed = by_hash[real.EVENT_SPEND_REJECTED_KILL_SWITCH[1]]

    assert per_call.status == PaymentStatus.REJECTED
    assert per_call.rejection_reason == RejectionReason.PER_CALL_MAX_EXCEEDED
    assert "ExceedsPerCallMax" in per_call.detail
    assert killed.rejection_reason == RejectionReason.KILL_SWITCH_ACTIVE


async def test_policy_events_are_logged_but_not_transactions(session_factory):
    txs, events = await _ingest(session_factory, real.EVENT_ALLOWLIST_ENTRY_ADDED, real.EVENT_KILL_SWITCH_ON)

    assert txs == []
    assert sorted(e.event_type for e in events) == ["allowlist_entry_added", "kill_switch_toggled"]


async def test_reingesting_same_spend_does_not_duplicate(session_factory):
    await _ingest(session_factory, real.EVENT_SPEND_APPROVED)
    txs, _ = await _ingest(session_factory, real.EVENT_SPEND_APPROVED)
    assert len(txs) == 1


def test_every_contract_reject_reason_is_mapped():
    assert set(CONTRACT_REASON_TO_REJECTION) == set(CONTRACT_REJECT_REASONS)


async def test_sync_worker_handles_rpc_errors_with_exponential_backoff_and_recovers(session_factory, caplog):
    """Consecutive RPC failures must be logged (never crash the loop), back off
    exponentially on a fake clock, and leave cursor/DB state consistent once
    the RPC recovers."""
    approved_event = decode_raw_event(*real.EVENT_SPEND_APPROVED)
    outcomes: list[object] = [
        SorobanCallError("rpc 503 unavailable"),
        TimeoutError("rpc read timeout"),
        ConnectionError("connection reset"),
        [approved_event],
    ]
    calls = 0

    class FlakyRpcClient:
        async def latest_ledger(self) -> int:
            return approved_event.ledger

        async def fetch_new_events(self, start_ledger: int, limit: int = 100):
            nonlocal calls
            outcome = outcomes[calls]
            calls += 1
            if isinstance(outcome, Exception):
                raise outcome
            return outcome

    recorded_delays: list[float] = []
    done = asyncio.Event()
    settings = make_settings(sync_poll_interval_seconds=5.0)
    worker: SyncWorker

    async def fake_wait(delay: float) -> None:
        recorded_delays.append(delay)
        if len(recorded_delays) >= len(outcomes):
            done.set()
            worker._stop_event.set()

    worker = SyncWorker(
        FlakyRpcClient(),  # type: ignore[arg-type]
        settings,
        max_backoff_seconds=60.0,
        wait_fn=fake_wait,
        session_provider=_make_session_provider(session_factory),
    )

    with caplog.at_level(logging.ERROR, logger="bridle.sync_worker"):
        worker.start()
        await asyncio.wait_for(done.wait(), timeout=2.0)
        await worker.stop()

    # Worker survived all 3 RPC errors and processed the 4th (recovered) poll.
    assert calls == 4
    # Exponential backoff: 5*2^1=10, 5*2^2=20, 5*2^3=40, then reset to base 5.0 after recovery.
    assert recorded_delays == [10.0, 20.0, 40.0, 5.0]
    assert len([r for r in caplog.records if r.levelno >= logging.ERROR]) == 3

    async with session_factory() as db:
        cursor = await db.get(SyncCursor, "default")
        txs = (await db.execute(select(Transaction))).scalars().all()
        events = (await db.execute(select(ContractEvent))).scalars().all()

    assert cursor is not None
    assert cursor.last_ledger == approved_event.ledger + 1
    assert len(txs) == 1
    assert txs[0].contract_tx_hash == approved_event.tx_hash
    assert len(events) == 1


async def test_sync_worker_caps_backoff_at_max_backoff_seconds(session_factory):
    class AlwaysFailingClient:
        async def latest_ledger(self) -> int:
            raise SorobanCallError("rpc down")

        async def fetch_new_events(self, start_ledger: int, limit: int = 100):
            raise SorobanCallError("rpc down")

    recorded_delays: list[float] = []
    done = asyncio.Event()
    settings = make_settings(sync_poll_interval_seconds=5.0)
    worker: SyncWorker

    async def fake_wait(delay: float) -> None:
        recorded_delays.append(delay)
        if len(recorded_delays) >= 5:
            done.set()
            worker._stop_event.set()

    worker = SyncWorker(
        AlwaysFailingClient(),  # type: ignore[arg-type]
        settings,
        max_backoff_seconds=30.0,
        wait_fn=fake_wait,
        session_provider=_make_session_provider(session_factory),
    )
    worker.start()
    await asyncio.wait_for(done.wait(), timeout=2.0)
    await worker.stop()

    assert recorded_delays == [10.0, 20.0, 30.0, 30.0, 30.0]
