"""Replay contract events for a ledger range into the local database."""

from __future__ import annotations

import argparse
import asyncio

from app.config import get_settings
from app.database import init_db, session_scope
from app.services.soroban_client import SorobanContractClient
from app.services.sync_worker import _ingest_event


async def backfill(from_ledger: int, to_ledger: int, dry_run: bool = False) -> int:
    """Fetch and optionally ingest events in the inclusive ledger range."""
    if from_ledger < 1:
        raise ValueError("--from must be at least 1")
    if to_ledger < from_ledger:
        raise ValueError("--to must be greater than or equal to --from")

    client = SorobanContractClient(get_settings())
    events = []
    try:
        # Query one ledger at a time: getEvents has no end-ledger parameter,
        # so a single request could return data beyond the requested range.
        for ledger in range(from_ledger, to_ledger + 1):
            events.extend(await client.fetch_new_events(start_ledger=ledger))
    finally:
        await client.close()

    # Each query can also return later ledgers; only ingest each requested
    # ledger once even when it appeared in multiple responses.
    in_range = list({(event.ledger, event.tx_hash, event.event_type, event.topic): event for event in events if from_ledger <= event.ledger <= to_ledger}.values())
    if dry_run:
        print(f"Dry run: found {len(in_range)} event(s) in ledgers {from_ledger}-{to_ledger}.")
        return len(in_range)

    await init_db()
    async with session_scope() as db:
        for event in in_range:
            await _ingest_event(db, event)
        await db.commit()
    print(f"Backfilled {len(in_range)} event(s) in ledgers {from_ledger}-{to_ledger}.")
    return len(in_range)


def main() -> None:
    parser = argparse.ArgumentParser(description="Replay contract events into the local transaction log.")
    parser.add_argument("--from", dest="from_ledger", type=int, required=True, metavar="LEDGER")
    parser.add_argument("--to", dest="to_ledger", type=int, required=True, metavar="LEDGER")
    parser.add_argument("--dry-run", action="store_true", help="Fetch and count events without writing to the database.")
    args = parser.parse_args()
    asyncio.run(backfill(args.from_ledger, args.to_ledger, args.dry_run))


if __name__ == "__main__":
    main()
