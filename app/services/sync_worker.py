"""
Background polling worker that keeps the local transaction log accurate
even when a spend happens on-chain without going through /relay (e.g. a
developer calling check_and_record_spend directly via CLI while testing).

v1 is a plain polling loop, not an event-streaming pipeline, per the
repo's stated non-goals — see README "Tuning the sync worker" for how to
adjust the interval.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Awaitable, Callable
from contextlib import AbstractAsyncContextManager

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.database import session_scope
from app.models import ContractEvent, PaymentStatus, RejectionReason, SyncCursor, Transaction
from app.services.soroban_client import (
    EVENT_SPEND_APPROVED,
    EVENT_SPEND_REJECTED,
    RawContractEvent,
    SorobanCallError,
    SorobanContractClient,
    parse_reject_reason,
)

logger = logging.getLogger("bridle.sync_worker")

DEFAULT_MAX_BACKOFF_SECONDS = 300.0


class SyncWorker:
    def __init__(
        self,
        client: SorobanContractClient,
        settings: Settings,
        *,
        max_backoff_seconds: float = DEFAULT_MAX_BACKOFF_SECONDS,
        wait_fn: Callable[[float], Awaitable[None]] | None = None,
        session_provider: Callable[[], AbstractAsyncContextManager[AsyncSession]] | None = None,
    ):
        self._client = client
        self._settings = settings
        self._max_backoff_seconds = max(max_backoff_seconds, settings.sync_poll_interval_seconds)
        self._wait_fn = wait_fn
        self._session_provider = session_provider or session_scope
        self._task: asyncio.Task | None = None
        self._stop_event = asyncio.Event()
        self._consecutive_failures = 0

    def start(self) -> None:
        if self._task is not None:
            return
        self._task = asyncio.create_task(self._run_loop(), name="bridle-sync-worker")

    async def stop(self) -> None:
        self._stop_event.set()
        if self._task is not None:
            await self._task

    def _next_delay_seconds(self) -> float:
        base = self._settings.sync_poll_interval_seconds
        if self._consecutive_failures <= 0:
            return base
        return float(min(base * (2**self._consecutive_failures), self._max_backoff_seconds))

    async def _wait(self, delay_seconds: float) -> None:
        if self._wait_fn is not None:
            await self._wait_fn(delay_seconds)
            return
        try:
            await asyncio.wait_for(self._stop_event.wait(), timeout=delay_seconds)
        except TimeoutError:
            pass

    async def _run_loop(self) -> None:
        logger.info("Sync worker starting (poll interval=%.1fs)", self._settings.sync_poll_interval_seconds)
        while not self._stop_event.is_set():
            try:
                await self.run_once()
                self._consecutive_failures = 0
            except Exception:  # noqa: BLE001 - a single bad poll must not kill the worker
                self._consecutive_failures += 1
                delay = self._next_delay_seconds()
                logger.exception(
                    "Sync worker iteration failed (%d consecutive failure(s)); backing off %.1fs",
                    self._consecutive_failures,
                    delay,
                )
                await self._wait(delay)
                continue

            await self._wait(self._next_delay_seconds())

    async def run_once(self) -> int:
        """Runs a single poll iteration. Returns the number of events ingested.
        Exposed separately from _run_loop so tests and manual scripts can
        trigger exactly one pass without spinning up the background task."""
        async with self._session_provider() as db:
            cursor = await db.get(SyncCursor, "default")
            if cursor is None:
                # First run ever: start from the current ledger rather than
                # 0 — Soroban RPC rejects startLedger=0, and RPC providers
                # only retain a limited event history anyway, so there's
                # nothing meaningful to backfill from the beginning of time.
                start_ledger = await self._client.latest_ledger()
                cursor = SyncCursor(id="default", last_ledger=start_ledger)
                db.add(cursor)
                await db.commit()
            start_ledger = cursor.last_ledger

        events = await self._client.fetch_new_events(start_ledger=start_ledger)
        if not events:
            return 0

        async with self._session_provider() as db:
            for event in events:
                await _ingest_event(db, event)
            cursor = await db.get(SyncCursor, "default")
            if cursor is None:  # created above on first run; only missing if the row was deleted mid-poll
                cursor = SyncCursor(id="default")
                db.add(cursor)
            cursor.last_ledger = max(e.ledger for e in events) + 1
            await db.commit()

        logger.info("Sync worker ingested %d event(s), cursor now at ledger %d", len(events), cursor.last_ledger)
        return len(events)


async def _ingest_event(db, event: RawContractEvent) -> None:
    db.add(
        ContractEvent(
            ledger=event.ledger,
            event_type=event.event_type,
            topic=event.topic,
            data=json.dumps(event.data),
        )
    )

    if event.event_type in (EVENT_SPEND_APPROVED, EVENT_SPEND_REJECTED):
        await _ingest_spend_event(db, event)
    # Every other confirmed event (daily_cap_updated, per_call_max_updated,
    # kill_switch_toggled, allowlist_entry_added/removed, agent_added/removed,
    # ownership_transfer_proposed/ownership_transferred) is logged to
    # ContractEvent above but doesn't produce a Transaction row — none of
    # them are payment attempts.


async def _ingest_spend_event(db, event: RawContractEvent) -> None:
    """Backfills a Transaction row for a spend that wasn't relayed through
    this backend. Deduped on contract_tx_hash so re-polling the same
    ledger range (or a relay call that also gets picked up here) never
    double-counts a spend.

    Shape verified against Bridle-Contract's docs/INTERFACE.md ("Events")
    and real testnet events: topics are [event name, agent, destination];
    data is a map with amount and token, plus spent_today/remaining_today
    (spend_approved) or reason, a RejectReason enum (spend_rejected).
    Fields are read strictly: a missing one raises, so the worker retries
    loudly instead of writing a wrong row.
    """
    existing = await db.scalar(select(Transaction).where(Transaction.contract_tx_hash == event.tx_hash))
    if existing is not None:
        return

    topics = event.topic.split(".")  # event_name.agent.destination, per soroban_client._decode_topic
    if len(topics) != 3:
        raise SorobanCallError(f"{event.event_type} should have 3 topics, got {event.topic!r}")
    _, agent, destination = topics

    approved = event.event_type == EVENT_SPEND_APPROVED
    if approved:
        reason, detail = None, "Backfilled from chain event (not relayed through this backend)."
    else:
        variant = parse_reject_reason(event.data["reason"])
        reason = CONTRACT_REASON_TO_REJECTION[variant]
        detail = f"Backfilled from chain event (not relayed through this backend). Contract reason: {variant}."

    db.add(
        Transaction(
            agent=agent,
            destination=destination,
            token=event.data["token"],
            amount=float(event.data["amount"]),
            status=PaymentStatus.APPROVED if approved else PaymentStatus.REJECTED,
            rejection_reason=reason,
            detail=detail,
            contract_tx_hash=event.tx_hash,
            source="sync",
        )
    )


# Contract RejectReason variant -> this API's RejectionReason. Variants with
# no pre-check equivalent (the contract checks things this backend can't see
# from a policy snapshot alone) map to chain_authorization_denied; the raw
# variant name is kept in the row's `detail`.
CONTRACT_REASON_TO_REJECTION: dict[str, RejectionReason] = {
    "KillSwitchActive": RejectionReason.KILL_SWITCH_ACTIVE,
    "DestinationNotAllowed": RejectionReason.DESTINATION_NOT_ALLOWLISTED,
    "ExceedsPerCallMax": RejectionReason.PER_CALL_MAX_EXCEEDED,
    "ExceedsDailyCap": RejectionReason.DAILY_CAP_EXCEEDED,
    "UnknownAgent": RejectionReason.CHAIN_AUTHORIZATION_DENIED,
    "InvalidAmount": RejectionReason.CHAIN_AUTHORIZATION_DENIED,
    "WrongToken": RejectionReason.CHAIN_AUTHORIZATION_DENIED,
}
