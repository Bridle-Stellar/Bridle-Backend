"""
Sync worker ingestion, fed with real spend events from Bridle-Contract's
testnet deployment (tests/fixtures/testnet_interface.py) decoded through
the same path fetch_new_events uses.
"""

import asyncio
from typing import cast

from sqlalchemy import select

from app.config import Settings
from app.models import ContractEvent, PaymentStatus, RejectionReason, SyncCursor, Transaction
from app.services.soroban_client import (
    CONTRACT_REJECT_REASONS,
    RawContractEvent,
    SorobanContractClient,
    decode_raw_event,
)
from app.services.sync_worker import CONTRACT_REASON_TO_REJECTION, SyncWorker, _ingest_event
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


class _LedgerFeedClient:
    """Fake SorobanContractClient backed by an appendable stream of decoded events."""

    def __init__(self, initial_ledger: int, initial_events: list[RawContractEvent] | None = None):
        self.initial_ledger = initial_ledger
        self.events: list[RawContractEvent] = list(initial_events or [])
        self.latest_ledger_calls = 0
        self.requested_start_ledgers: list[int] = []
        self._on_fetch: asyncio.Event | None = None

    def arm_fetch_signal(self) -> asyncio.Event:
        self._on_fetch = asyncio.Event()
        return self._on_fetch

    async def latest_ledger(self) -> int:
        self.latest_ledger_calls += 1
        return self.initial_ledger

    async def fetch_new_events(self, start_ledger: int) -> list[RawContractEvent]:
        self.requested_start_ledgers.append(start_ledger)
        matched = [event for event in self.events if event.ledger >= start_ledger]
        if self._on_fetch is not None:
            self._on_fetch.set()
        return matched


async def _db_state(session_factory):
    async with session_factory() as db:
        cursor = await db.get(SyncCursor, "default")
        events = (await db.execute(select(ContractEvent).order_by(ContractEvent.ledger))).scalars().all()
        txs = (await db.execute(select(Transaction).order_by(Transaction.contract_tx_hash))).scalars().all()
    return cursor, events, txs


async def test_sync_worker_resumes_from_stored_cursor_after_restart(session_factory):
    batch_1 = [
        decode_raw_event(*real.EVENT_ALLOWLIST_ENTRY_ADDED),  # ledger 5089635
        decode_raw_event(*real.EVENT_SPEND_APPROVED),  # ledger 5089637
    ]
    batch_2 = [
        decode_raw_event(*real.EVENT_SPEND_REJECTED_PER_CALL),  # ledger 5089639
        decode_raw_event(*real.EVENT_KILL_SWITCH_ON),  # ledger 5089641
        decode_raw_event(*real.EVENT_SPEND_REJECTED_KILL_SWITCH),  # ledger 5089643
    ]

    client = _LedgerFeedClient(initial_ledger=5089635, initial_events=batch_1)
    settings = Settings(sync_poll_interval_seconds=0.05)

    worker_1 = SyncWorker(
        cast(SorobanContractClient, client),
        settings,
        session_provider=session_factory,
    )
    ingested_1 = await worker_1.run_once()
    assert ingested_1 == 2

    cursor, events, txs = await _db_state(session_factory)
    assert cursor is not None
    assert cursor.last_ledger == 5089638
    assert [e.ledger for e in events] == [5089635, 5089637]
    assert len(txs) == 1

    # Simulate stop + new events arriving on-chain while the worker is down.
    client.events.extend(batch_2)

    # Fresh SyncWorker instance simulates process restart against the same DB.
    worker_2 = SyncWorker(
        cast(SorobanContractClient, client),
        settings,
        session_provider=session_factory,
    )
    ingested_2 = await worker_2.run_once()
    assert ingested_2 == 3

    cursor, events, txs = await _db_state(session_factory)
    assert cursor is not None
    assert cursor.last_ledger == 5089644
    # Initial boot queried latest_ledger once; restart resumed strictly from stored cursor.
    assert client.latest_ledger_calls == 1
    assert client.requested_start_ledgers == [5089635, 5089638]
    # No gaps and no duplicates across the restart boundary.
    assert [e.ledger for e in events] == [5089635, 5089637, 5089639, 5089641, 5089643]
    assert {tx.contract_tx_hash for tx in txs} == {
        real.EVENT_SPEND_APPROVED[1],
        real.EVENT_SPEND_REJECTED_PER_CALL[1],
        real.EVENT_SPEND_REJECTED_KILL_SWITCH[1],
    }
    assert len(txs) == 3


async def test_sync_worker_handles_empty_range_and_preserves_cursor_across_restart(session_factory):
    client = _LedgerFeedClient(initial_ledger=5089635, initial_events=[])
    settings = Settings(sync_poll_interval_seconds=0.05)

    worker_1 = SyncWorker(
        cast(SorobanContractClient, client),
        settings,
        session_provider=session_factory,
    )
    # First poll has no events, but initial cursor must still be persisted.
    assert await worker_1.run_once() == 0
    cursor, events, txs = await _db_state(session_factory)
    assert cursor is not None
    assert cursor.last_ledger == 5089635
    assert events == []
    assert txs == []

    # Restart while range is still empty: resumes from 5089635 without re-bootstrapping latest_ledger.
    worker_2 = SyncWorker(
        cast(SorobanContractClient, client),
        settings,
        session_provider=session_factory,
    )
    assert await worker_2.run_once() == 0
    cursor, _, _ = await _db_state(session_factory)
    assert cursor is not None
    assert cursor.last_ledger == 5089635
    assert client.latest_ledger_calls == 1

    # Event lands right on the stored start ledger (5089635) and must not be missed.
    client.events.append(decode_raw_event(*real.EVENT_ALLOWLIST_ENTRY_ADDED))
    assert await worker_2.run_once() == 1
    cursor, events, _ = await _db_state(session_factory)
    assert cursor is not None
    assert cursor.last_ledger == 5089636
    assert [e.ledger for e in events] == [5089635]

    # Subsequent empty poll leaves cursor at 5089636 without advancing or crashing.
    assert await worker_2.run_once() == 0
    cursor, events, _ = await _db_state(session_factory)
    assert cursor is not None
    assert cursor.last_ledger == 5089636
    assert len(events) == 1
    assert client.requested_start_ledgers == [5089635, 5089635, 5089635, 5089636]


async def test_sync_worker_stop_and_restart_loop_continues_without_gap_or_duplicate(session_factory):
    client = _LedgerFeedClient(
        initial_ledger=5089637,
        initial_events=[decode_raw_event(*real.EVENT_SPEND_APPROVED)],  # ledger 5089637
    )
    settings = Settings(sync_poll_interval_seconds=60.0)

    # Start worker 1's real background task, let it complete one poll, then stop it.
    first_poll = client.arm_fetch_signal()
    worker_1 = SyncWorker(
        cast(SorobanContractClient, client),
        settings,
        session_provider=session_factory,
    )
    worker_1.start()
    await asyncio.wait_for(first_poll.wait(), timeout=2.0)
    await worker_1.stop()

    cursor, events, txs = await _db_state(session_factory)
    assert cursor is not None
    assert cursor.last_ledger == 5089638
    assert len(events) == 1
    assert len(txs) == 1

    # New spend arrives while stopped; start a fresh SyncWorker loop to simulate restart.
    client.events.append(decode_raw_event(*real.EVENT_SPEND_REJECTED_PER_CALL))  # ledger 5089639
    second_poll = client.arm_fetch_signal()
    worker_2 = SyncWorker(
        cast(SorobanContractClient, client),
        settings,
        session_provider=session_factory,
    )
    worker_2.start()
    await asyncio.wait_for(second_poll.wait(), timeout=2.0)
    await worker_2.stop()

    cursor, events, txs = await _db_state(session_factory)
    assert cursor is not None
    assert cursor.last_ledger == 5089640
    assert client.latest_ledger_calls == 1
    assert client.requested_start_ledgers == [5089637, 5089638]
    assert [e.ledger for e in events] == [5089637, 5089639]
    assert {tx.contract_tx_hash for tx in txs} == {
        real.EVENT_SPEND_APPROVED[1],
        real.EVENT_SPEND_REJECTED_PER_CALL[1],
    }
    assert len(txs) == 2
