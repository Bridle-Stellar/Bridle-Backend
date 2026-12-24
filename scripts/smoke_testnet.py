#!/usr/bin/env python3
"""
Opt-in smoke test against a live Bridle Contract deployment.

Reads the contract's get_policy() and get_spend_status(), then runs a
read-only preview_spend() for one agent and payee, and prints all three.
It never signs, submits or moves funds, so no secret key is involved: only
addresses and an amount.

    BRIDLE_SMOKE=1 BRIDLE_CONTRACT_ID=C... python scripts/smoke_testnet.py

Configuration comes from the environment (or .env, read by
app.config.Settings):

    BRIDLE_SMOKE              must be 1; otherwise the script only prints a
                              skip notice and exits 0
    BRIDLE_CONTRACT_ID        the Bridle Contract instance to check (required)
    SOROBAN_RPC_URL           default https://soroban-testnet.stellar.org
    NETWORK_PASSPHRASE        default "Test SDF Network ; September 2015"
    BRIDLE_SMOKE_AGENT        agent to preview a spend for; default: the
                              contract's first registered agent
    BRIDLE_SMOKE_DESTINATION  payee; default: the first allowlisted address
    BRIDLE_SMOKE_TOKEN        "native" (XLM) or a SEP-41 contract ID; default native
    BRIDLE_SMOKE_AMOUNT       amount in stroops (10_000_000 = 1 XLM); default 10_000_000

Exit codes: 0 every read succeeded, 1 a read failed (including preview_spend
on a contract older than v0.2), 2 configuration is incomplete.
"""

from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path

# Running `python scripts/smoke_testnet.py` puts scripts/ on sys.path, not the
# repo root, and `app` is not installed as a package.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.config import Settings  # noqa: E402
from app.services.soroban_client import (  # noqa: E402
    PolicySnapshot,
    SorobanContractClient,
    SpendOutcome,
    SpendStatus,
    resolve_token_contract_id,
)

STROOPS_PER_UNIT = 10_000_000


def _amount(stroops: int) -> str:
    return f"{stroops / STROOPS_PER_UNIT:g} ({stroops} stroops)"


def _print_policy(contract_id: str, snapshot: PolicySnapshot, status: SpendStatus) -> None:
    print(f"contract      {contract_id}")
    print(f"owner         {snapshot.owner}")
    print(f"token         {snapshot.token}")
    print(f"daily cap     {_amount(snapshot.daily_cap)}")
    print(f"per-call max  {_amount(snapshot.per_call_max)}")
    print(f"kill switch   {'ON (every spend is rejected)' if snapshot.kill_switch_active else 'off'}")
    print(f"agents        {', '.join(snapshot.agents) or '(none)'}")
    print(f"allowlist     {', '.join(e.destination for e in snapshot.allowlist) or '(empty)'}")
    print(f"spent today   {_amount(status.spent_today)}")
    print(f"remaining     {_amount(status.remaining_today)}")


def _print_preview(agent: str, destination: str, token: str, amount: int, outcome: SpendOutcome) -> None:
    print(f"\npreview_spend(agent={agent}, destination={destination}, token={token}, amount={_amount(amount)})")
    if outcome.approved:
        spent = outcome.spent_today or 0
        remaining = outcome.remaining_today or 0
        print(f"  approved: spent_today {_amount(spent)}, remaining {_amount(remaining)}")
    else:
        print(f"  rejected: {outcome.reason}")


async def _smoke(settings: Settings) -> int:
    client = SorobanContractClient(settings)
    try:
        try:
            snapshot = await client.get_policy_snapshot()
            status = await client.get_spend_status()
        except Exception as exc:  # any failed chain read is this script's result, not a crash
            print(f"get_policy/get_spend_status failed: {exc}", file=sys.stderr)
            return 1

        print("policy\n")
        _print_policy(settings.bridle_contract_id, snapshot, status)

        agent = os.environ.get("BRIDLE_SMOKE_AGENT") or (snapshot.agents[0] if snapshot.agents else "")
        destination = os.environ.get("BRIDLE_SMOKE_DESTINATION") or (snapshot.allowlist[0].destination if snapshot.allowlist else "")
        if not agent or not destination:
            missing = "AGENT" if not agent else "DESTINATION"
            print(
                f"\nNo {missing.lower()} to preview: pass BRIDLE_SMOKE_{missing} (the contract lists none of its own).",
                file=sys.stderr,
            )
            return 2

        token = os.environ.get("BRIDLE_SMOKE_TOKEN", "native")
        amount = int(os.environ.get("BRIDLE_SMOKE_AMOUNT", str(STROOPS_PER_UNIT)))
        try:
            outcome = await client.preview_spend(agent, destination, resolve_token_contract_id(token, settings.network_passphrase), amount)
        except Exception as exc:  # as above: report the failure instead of a traceback
            print(f"\npreview_spend failed: {exc}", file=sys.stderr)
            print("Note: preview_spend requires Bridle Contract v0.2 or newer.", file=sys.stderr)
            return 1

        _print_preview(agent, destination, token, amount, outcome)
        return 0
    finally:
        await client.close()


def main() -> int:
    if os.environ.get("BRIDLE_SMOKE") != "1":
        print("Skipped: this smoke test only runs against a live network. Set BRIDLE_SMOKE=1 to run it.")
        return 0

    settings = Settings()
    if not settings.bridle_contract_id:
        print("BRIDLE_CONTRACT_ID is not set; nothing to check.", file=sys.stderr)
        return 2

    return asyncio.run(_smoke(settings))


if __name__ == "__main__":
    sys.exit(main())
