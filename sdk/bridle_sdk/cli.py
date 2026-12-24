"""
`bridle`: check an agent's Bridle budget from a terminal.

    bridle status                        today's spend, cap, remaining budget and kill switch
    bridle check [--min-remaining N]     exit 0 if the agent can spend now (at least N left), 1 if not
    bridle preview AMOUNT [--destination G...]
                                         would a payment of AMOUNT pass the policy, and what is left after it

Every command only reads GET /policy from the relay. Nothing is signed or
paid, and no agent secret key is needed. Amounts are integers in the
token's smallest unit. Add --json for machine-readable output.

The relay comes from --relay-url / --api-key, or BRIDLE_RELAY_URL /
BRIDLE_API_KEY. The preview mirrors the relay's own pre-check (kill switch,
allowlist, per-call maximum, daily cap, in that order); the contract stays
the authority on the real payment.

Exit codes:
    0  OK (status read; check passed; preview would be approved)
    1  check failed, or preview would be rejected
    2  usage or configuration error
    3  the relay could not be reached or answered with an error
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections.abc import Callable, Sequence
from typing import Any, TextIO

import httpx

from bridle_sdk.client import API_KEY_HEADER, DEFAULT_TIMEOUT_SECONDS

EXIT_OK = 0
EXIT_FAILED = 1
EXIT_USAGE = 2
EXIT_RELAY_ERROR = 3


class RelayError(Exception):
    """The relay could not be reached, refused the request or returned something unusable."""


def fetch_policy(
    relay_url: str,
    *,
    api_key: str | None = None,
    fresh: bool = False,
    timeout: float = DEFAULT_TIMEOUT_SECONDS,
    transport: httpx.BaseTransport | None = None,
) -> dict[str, Any]:
    """GET /policy from the relay, raising RelayError for anything but a usable 200."""
    headers = {API_KEY_HEADER: api_key} if api_key else {}
    try:
        with httpx.Client(base_url=relay_url.rstrip("/"), headers=headers, timeout=timeout, transport=transport) as http:
            response = http.get("/policy", params={"fresh": "true" if fresh else "false"})
    except httpx.HTTPError as exc:
        raise RelayError(f"Could not reach the Bridle relay at {relay_url}: {type(exc).__name__}: {exc}") from exc
    if response.status_code == 401:
        raise RelayError("The Bridle relay refused the API key (401). Pass --api-key or set BRIDLE_API_KEY.")
    if response.status_code != 200:
        raise RelayError(f"The Bridle relay answered {response.status_code} for /policy: {response.text[:300]}")
    try:
        policy = response.json()
    except ValueError as exc:
        raise RelayError("The Bridle relay returned a /policy response that is not JSON.") from exc
    missing = [k for k in ("daily_cap", "per_call_max", "spent_today", "remaining_today", "kill_switch_active") if k not in policy]
    if missing:
        raise RelayError(f"The Bridle relay's /policy response is missing {', '.join(missing)}.")
    return policy


def summarize(policy: dict[str, Any]) -> dict[str, Any]:
    """The budget fields an operator cares about, from a /policy response."""
    return {
        "token": policy.get("token"),
        "daily_cap": policy["daily_cap"],
        "per_call_max": policy["per_call_max"],
        "spent_today": policy["spent_today"],
        "remaining_today": policy["remaining_today"],
        "kill_switch_active": policy["kill_switch_active"],
        "period_start": policy.get("period_start"),
        "fetched_at": policy.get("fetched_at"),
    }


def evaluate_check(policy: dict[str, Any], min_remaining: int) -> dict[str, Any]:
    """Can the agent spend at all right now, with at least `min_remaining` left today?"""
    problems = []
    if policy["kill_switch_active"]:
        problems.append("kill_switch_active")
    if policy["remaining_today"] < min_remaining:
        problems.append("budget_below_minimum")
    return {**summarize(policy), "ok": not problems, "min_remaining": min_remaining, "problems": problems}


def evaluate_preview(policy: dict[str, Any], amount: int, destination: str | None) -> dict[str, Any]:
    """Would a payment of `amount` (to `destination`, if given) pass the policy?
    Mirrors the relay's pre-check order, so `reason` names the rejection the
    relay would report first."""
    reason: str | None = None
    message: str | None = None
    allowlist = [entry.get("destination") for entry in policy.get("allowlist") or []]
    spent_after = policy["spent_today"] + amount
    if policy["kill_switch_active"]:
        reason, message = "kill_switch_active", "Spending is currently halted by the kill switch."
    elif destination is not None and destination not in allowlist:
        reason, message = "destination_not_allowlisted", f"Destination {destination} is not on the allowlist."
    elif amount > policy["per_call_max"]:
        reason, message = "per_call_max_exceeded", f"Amount {amount} exceeds the per-call max of {policy['per_call_max']}."
    elif spent_after > policy["daily_cap"]:
        reason = "daily_cap_exceeded"
        message = f"Amount {amount} would bring today's spend to {spent_after}, exceeding the cap of {policy['daily_cap']}."
    return {
        **summarize(policy),
        "amount": amount,
        "destination": destination,
        "allowlist_checked": destination is not None,
        "approved": reason is None,
        "reason": reason,
        "message": message,
        "spent_after": spent_after,
        "remaining_after": policy["daily_cap"] - spent_after,
    }


# -- output ---------------------------------------------------------------------


def _render_budget(result: dict[str, Any]) -> list[str]:
    lines = []
    if result.get("token"):
        lines.append(f"token:           {result['token']}")
    lines += [
        f"spent today:     {result['spent_today']}",
        f"remaining today: {result['remaining_today']}",
        f"daily cap:       {result['daily_cap']}",
        f"per-call max:    {result['per_call_max']}",
        f"kill switch:     {'ACTIVE' if result['kill_switch_active'] else 'off'}",
    ]
    if result.get("fetched_at"):
        lines.append(f"read at:         {result['fetched_at']}")
    return lines


def _render_check(result: dict[str, Any]) -> list[str]:
    if result["ok"]:
        head = f"OK: the agent can spend; {result['remaining_today']} left today."
    else:
        why = {
            "kill_switch_active": "the kill switch is active",
            "budget_below_minimum": f"{result['remaining_today']} left today, below the minimum of {result['min_remaining']}",
        }
        head = "FAIL: " + "; ".join(why[p] for p in result["problems"]) + "."
    return [head, *_render_budget(result)]


def _render_preview(result: dict[str, Any]) -> list[str]:
    if result["approved"]:
        head = f"APPROVED: a payment of {result['amount']} would pass; {result['remaining_after']} would be left today."
    else:
        head = f"REJECTED ({result['reason']}): {result['message']}"
    lines = [head]
    if not result["allowlist_checked"]:
        lines.append("note: no --destination given, so the allowlist was not checked.")
    return lines + _render_budget(result)


# -- entry point ----------------------------------------------------------------


def _non_negative_int(value: str) -> int:
    try:
        number = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"{value!r} is not an integer") from None
    if number < 0:
        raise argparse.ArgumentTypeError("must not be negative")
    return number


def _positive_int(value: str) -> int:
    number = _non_negative_int(value)
    if number == 0:
        raise argparse.ArgumentTypeError("must be greater than zero")
    return number


def build_parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--relay-url", default=None, help="Bridle relay base URL (default: $BRIDLE_RELAY_URL)")
    common.add_argument("--api-key", default=None, help="Relay API key (default: $BRIDLE_API_KEY)")
    common.add_argument("--json", action="store_true", help="Print the result as JSON")
    common.add_argument("--fresh", action="store_true", help="Bypass the relay's policy cache and read the chain now")
    common.add_argument("--timeout", type=float, default=DEFAULT_TIMEOUT_SECONDS, help="Request timeout in seconds")

    parser = argparse.ArgumentParser(
        prog="bridle",
        description="Check a Bridle agent's budget. Read-only: nothing is signed or paid.",
        epilog="Exit codes: 0 OK, 1 check failed or preview rejected, 2 usage error, 3 relay error.",
    )
    sub = parser.add_subparsers(dest="command", required=True, metavar="{status,check,preview}")
    sub.add_parser("status", parents=[common], help="Show today's spend, cap, remaining budget and kill switch")
    check = sub.add_parser("check", parents=[common], help="Exit 0 if the agent can spend now, 1 if not")
    check.add_argument(
        "--min-remaining",
        type=_positive_int,
        default=1,
        metavar="N",
        help="Fail unless at least N (smallest units) is left today (default: 1)",
    )
    preview = sub.add_parser("preview", parents=[common], help="Would a payment of AMOUNT pass, and what would be left?")
    preview.add_argument("amount", type=_positive_int, help="Amount in the token's smallest unit")
    preview.add_argument("--destination", default=None, help="Destination address, to check it against the allowlist")
    return parser


def main(
    argv: Sequence[str] | None = None,
    *,
    env: dict[str, str] | None = None,
    stdout: TextIO | None = None,
    stderr: TextIO | None = None,
    transport: httpx.BaseTransport | None = None,
) -> int:
    env = dict(os.environ) if env is None else env
    out = stdout or sys.stdout
    err = stderr or sys.stderr
    args = build_parser().parse_args(argv)

    relay_url = (args.relay_url or env.get("BRIDLE_RELAY_URL") or "").strip()
    if not relay_url.startswith(("http://", "https://")):
        print("bridle: error: set --relay-url or BRIDLE_RELAY_URL to the relay's http(s) URL.", file=err)
        return EXIT_USAGE
    api_key = args.api_key or env.get("BRIDLE_API_KEY") or None

    try:
        policy = fetch_policy(relay_url, api_key=api_key, fresh=args.fresh, timeout=args.timeout, transport=transport)
    except RelayError as exc:
        if args.json:
            print(json.dumps({"error": "relay_error", "message": str(exc)}), file=out)
        print(f"bridle: error: {exc}", file=err)
        return EXIT_RELAY_ERROR

    render: Callable[[dict[str, Any]], list[str]]
    if args.command == "status":
        result, code, render = summarize(policy), EXIT_OK, _render_budget
    elif args.command == "check":
        result = evaluate_check(policy, args.min_remaining)
        code, render = (EXIT_OK if result["ok"] else EXIT_FAILED), _render_check
    else:
        result = evaluate_preview(policy, args.amount, args.destination)
        code, render = (EXIT_OK if result["approved"] else EXIT_FAILED), _render_preview

    if args.json:
        print(json.dumps(result, indent=2), file=out)
    else:
        print("\n".join(render(result)), file=out)
    return code


def run() -> None:
    sys.exit(main())


if __name__ == "__main__":
    run()
