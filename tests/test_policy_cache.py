"""
Unit tests for PolicyStateCache's TTL behaviour, with the clock faked.

`tests/test_policy_api.py` covers the cache as seen through GET /policy
with a TTL long enough that it never expires mid-test. These tests target
the risky part instead: when exactly a cached snapshot counts as expired,
what a forced refresh writes back for later reads, and that concurrent
readers of a cold or expired cache share a single chain read
(single-flight) rather than firing one RPC per request.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, replace
from datetime import datetime, timezone

import pytest

from app.services import policy_cache as policy_cache_module
from app.services.policy_cache import PolicyStateCache
from app.services.soroban_client import AllowlistEntry, PolicySnapshot, PolicyView, SpendStatus

TTL = 2.0  # mirrors the default policy_cache_ttl_seconds

OWNER = "GOWNER0000000000000000000000000000000000000000000000000"
MERCHANT = "GMERCHANT000000000000000000000000000000000000000000000"


def make_view() -> PolicyView:
    return PolicyView(
        snapshot=PolicySnapshot(
            owner=OWNER,
            agents=[],
            token="native",
            daily_cap=10_000_000,
            per_call_max=5_000_000,
            kill_switch_active=False,
            allowlist=[AllowlistEntry(destination=MERCHANT, category="compute")],
        ),
        status=SpendStatus(
            daily_cap=10_000_000,
            period_start=1_791_417_600,
            spent_today=0,
            remaining_today=10_000_000,
        ),
        fetched_at=datetime(2026, 10, 8, 15, 30, tzinfo=timezone.utc),
    )


VIEW = make_view()
KILL_SWITCH_ON = replace(VIEW, snapshot=replace(VIEW.snapshot, kill_switch_active=True))
SPENT_MORE = replace(VIEW, status=replace(VIEW.status, spent_today=7_000_000, remaining_today=3_000_000))


@dataclass
class FakeClock:
    """Stands in for the `time` module: monotonic() only moves when told to."""

    now: float = 1_000.0

    def monotonic(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


@dataclass
class FakeChainClient:
    """Serves whatever `view` currently is, counting reads and how many of
    them overlapped in flight — the observable the single-flight tests
    assert on."""

    view: PolicyView
    reads: int = 0
    error: Exception | None = None
    in_flight: int = 0
    max_in_flight: int = 0
    gate: asyncio.Event | None = None

    async def get_policy_view(self) -> PolicyView:
        self.reads += 1
        self.in_flight += 1
        self.max_in_flight = max(self.max_in_flight, self.in_flight)
        try:
            if self.gate is not None:
                await self.gate.wait()
            if self.error is not None:
                raise self.error
            return self.view
        finally:
            self.in_flight -= 1


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> FakeClock:
    fake = FakeClock()
    monkeypatch.setattr(policy_cache_module, "time", fake)
    return fake


@pytest.fixture
def chain() -> FakeChainClient:
    return FakeChainClient(view=VIEW)


@pytest.fixture
def cache(chain: FakeChainClient) -> PolicyStateCache:
    return PolicyStateCache(chain, ttl_seconds=TTL)


async def test_first_read_fetches_from_the_chain(chain: FakeChainClient, cache: PolicyStateCache) -> None:
    assert await cache.get_view() is VIEW
    assert chain.reads == 1


async def test_read_within_ttl_is_a_hit_with_no_second_rpc(chain: FakeChainClient, cache: PolicyStateCache, clock: FakeClock) -> None:
    first = await cache.get_view()

    clock.advance(TTL - 0.001)  # still inside the window, just barely

    assert await cache.get_view() is first
    assert chain.reads == 1


async def test_get_returns_the_merged_state_without_a_new_fetch(chain: FakeChainClient, cache: PolicyStateCache, clock: FakeClock) -> None:
    state = await cache.get()

    clock.advance(TTL / 2)

    assert await cache.get() == VIEW.to_state()
    assert state == VIEW.to_state()
    assert chain.reads == 1


async def test_ttl_boundary_counts_as_expired(chain: FakeChainClient, cache: PolicyStateCache, clock: FakeClock) -> None:
    await cache.get_view()

    clock.advance(TTL)  # (now - fetched_at) == ttl means stale, not fresh

    chain.view = KILL_SWITCH_ON
    assert await cache.get_view() is KILL_SWITCH_ON
    assert chain.reads == 2


async def test_expired_entry_serves_the_owner_update_not_the_stale_snapshot(
    chain: FakeChainClient, cache: PolicyStateCache, clock: FakeClock
) -> None:
    await cache.get_view()

    clock.advance(TTL + 1)
    chain.view = SPENT_MORE  # spend moved on-chain since the snapshot

    state = await cache.get()

    assert state.spent_today == SPENT_MORE.status.spent_today
    assert chain.reads == 2


async def test_forced_refresh_within_ttl_rereads_and_backs_later_cached_reads(
    chain: FakeChainClient, cache: PolicyStateCache, clock: FakeClock
) -> None:
    await cache.get_view()

    chain.view = KILL_SWITCH_ON  # owner flips the kill switch on-chain
    assert await cache.get_view(force_refresh=True) is KILL_SWITCH_ON
    assert chain.reads == 2

    clock.advance(TTL / 2)  # the refreshed entry gets its own full TTL window

    assert await cache.get_view() is KILL_SWITCH_ON
    assert chain.reads == 2


async def test_invalidate_forces_a_requery_even_inside_the_ttl(chain: FakeChainClient, cache: PolicyStateCache, clock: FakeClock) -> None:
    await cache.get_view()

    chain.view = KILL_SWITCH_ON  # owner update recorded on-chain
    cache.invalidate()

    assert await cache.get_view() is KILL_SWITCH_ON
    assert chain.reads == 2


async def test_failed_refresh_keeps_the_previous_snapshot_and_retries_on_the_next_read(
    chain: FakeChainClient, cache: PolicyStateCache, clock: FakeClock
) -> None:
    held = await cache.get_view()

    clock.advance(TTL + 1)
    chain.error = ConnectionError("rpc unreachable")
    with pytest.raises(ConnectionError):
        await cache.get_view()

    chain.error = None
    assert await cache.get_view() is held  # never replaced by a default
    assert chain.reads == 3  # priming read, failed attempt, retry


async def test_concurrent_cold_reads_share_a_single_chain_call(chain: FakeChainClient, cache: PolicyStateCache) -> None:
    chain.gate = asyncio.Event()
    tasks = [asyncio.create_task(cache.get_view()) for _ in range(5)]

    await asyncio.sleep(0)  # let every reader pile up before the fetch completes
    chain.gate.set()
    results = await asyncio.gather(*tasks)

    assert all(result is VIEW for result in results)
    assert chain.reads == 1
    assert chain.max_in_flight == 1


async def test_concurrent_reads_after_expiry_still_share_one_refresh(
    chain: FakeChainClient, cache: PolicyStateCache, clock: FakeClock
) -> None:
    await cache.get_view()

    clock.advance(TTL + 1)
    chain.gate = asyncio.Event()
    tasks = [asyncio.create_task(cache.get_view()) for _ in range(5)]

    await asyncio.sleep(0)
    chain.gate.set()
    results = await asyncio.gather(*tasks)

    assert all(result is VIEW for result in results)
    assert chain.reads == 2  # the priming read plus exactly one refresh
    assert chain.max_in_flight == 1
