"""
Framework-neutral agent tools over Bridle, shared by the MCP server and the
LangChain and CrewAI integrations.

Each tool is an async method returning a JSON-serialisable dict. Failures
the model can act on (a policy rejection, a bad argument, a relay error)
raise BridleToolError with a message written for the model; each adapter
turns that into its framework's error convention. Payments always go
through BridleClient, so the on-chain check and verify-before-signing
decide, never these wrappers.
"""

from __future__ import annotations

import asyncio
import concurrent.futures
from collections.abc import Callable, Coroutine
from typing import Any, TypeVar

import httpx

from bridle_sdk.client import API_KEY_HEADER, BridleClient, _response_json
from bridle_sdk.exceptions import BridleRejected, BridleUpstreamError, BridleVerificationError
from bridle_sdk.x402 import X402Error, X402PaymentFailed

MAX_BODY_CHARS = 20_000
MAX_PAGE = 200
DEFAULT_MAX_RESPONSE_BYTES = 1_048_576  # 1 MiB
T = TypeVar("T")

DESCRIPTIONS = {
    "get_policy": (
        "Read the agent's on-chain Bridle spending policy: allowlisted destinations, daily cap, per-call maximum, "
        "kill switch, and today's spend and remaining budget. Amounts are in the token's smallest unit."
    ),
    "get_spend_summary": "Total spent, the cap and the remaining budget for the current daily period.",
    "list_transactions": "Recent payment attempts logged by Bridle, newest first, with the reason for each rejection.",
    "pay": (
        "Pay `amount` (integer, smallest units: 10000000 = 1.0 XLM or USDC) of `token` to the Stellar address "
        "`destination` through Bridle. The on-chain policy decides; a rejection is final for this request: do not "
        "retry it with a split or altered amount."
    ),
    "fetch_paid_url": (
        "GET an http(s) URL. If it demands payment (HTTP 402, x402), pay through Bridle, never more than "
        "`max_amount` (smallest units) and only if the on-chain policy approves, then return the response."
    ),
}

PAYMENT_TOOLS = ("pay", "fetch_paid_url")


class BridleToolError(Exception):
    """A failure to report to the model, with a message it can act on."""


class ResponseTooLargeError(BridleToolError):
    """Raised when a fetched response body exceeds the configured byte limit."""

    def __init__(self, limit_bytes: int, actual_bytes: int | None = None) -> None:
        self.limit_bytes = limit_bytes
        self.actual_bytes = actual_bytes
        detail = f" ({actual_bytes} bytes)" if actual_bytes is not None else ""
        super().__init__(
            f"Response body exceeded the maximum allowed size of {limit_bytes} bytes{detail}."
        )


class BridleTools:
    """The tools, bound to one relay and (for payments) one BridleClient.

    Without `client`, only the read-only tools work; `payments_enabled` is
    False and adapters do not offer the payment tools."""

    def __init__(
        self,
        relay_url: str,
        *,
        api_key: str | None = None,
        client: BridleClient | None = None,
        http_factory: Callable[[], httpx.AsyncClient] | None = None,
        timeout: float = 15.0,
        max_response_bytes: int = DEFAULT_MAX_RESPONSE_BYTES,
    ):
        if not relay_url.startswith(("http://", "https://")):
            raise ValueError("relay_url must be an http(s) URL.")
        if isinstance(max_response_bytes, bool) or not isinstance(max_response_bytes, int) or max_response_bytes <= 0:
            raise ValueError("max_response_bytes must be a positive integer.")
        self._relay_url = relay_url.rstrip("/")
        self._headers = {API_KEY_HEADER: api_key} if api_key else {}
        self._client = client
        self._http_factory = http_factory
        self._timeout = timeout
        self._max_response_bytes = max_response_bytes

    @classmethod
    def for_client(cls, client: BridleClient, **kwargs: Any) -> BridleTools:
        """Tools that read from and pay through `client`'s relay, with its API key."""
        return cls(client.relay_url, api_key=client.api_key, client=client, **kwargs)

    @property
    def payments_enabled(self) -> bool:
        """Whether `pay` and `fetch_paid_url` can be used."""
        return self._client is not None

    # -- read-only ------------------------------------------------------------------

    async def get_policy(self, fresh: bool = False) -> dict:
        """The on-chain spending policy and today's spend. `fresh` bypasses the
        relay's short cache and reads the chain now."""
        return await self._relay_get("/policy", {"fresh": "true" if fresh else "false"})

    async def get_spend_summary(self) -> dict:
        """Total spent, the cap and the remaining budget for the current daily period."""
        return await self._relay_get("/transactions/summary")

    async def list_transactions(self, status: str | None = None, limit: int = 20) -> dict:
        """Recent payment attempts, newest first. `status` is "approved",
        "rejected" or None for both; `limit` is 1 to 200."""
        if status not in (None, "approved", "rejected"):
            raise BridleToolError("status must be 'approved', 'rejected' or omitted.")
        if not 1 <= limit <= MAX_PAGE:
            raise BridleToolError(f"limit must be between 1 and {MAX_PAGE}.")
        params: dict[str, Any] = {"limit": limit}
        if status:
            params["status"] = status
        return await self._relay_get("/transactions", params)

    # -- payments -------------------------------------------------------------------

    async def pay(self, destination: str, amount: int, token: str = "native", resource: str | None = None) -> dict:
        """Pay `amount` (smallest units) of `token` to `destination` through
        Bridle. Raises BridleToolError if the policy rejects it, or if
        payments are not enabled."""
        client = self._payments()
        if isinstance(amount, bool) or not isinstance(amount, int) or amount <= 0:
            raise BridleToolError("amount must be a positive integer in the token's smallest unit.")
        try:
            result = await client.pay_async(destination=destination, amount=amount, token=token, resource=resource)
        except Exception as exc:
            raise _as_tool_error(exc, during_payment=True) from exc
        return {
            "status": result.status,
            "transaction_id": result.transaction_id,
            "payment_tx_hash": result.payment_tx_hash,
            "contract_tx_hash": result.contract_tx_hash,
            "spent_today": result.spent_today,
            "remaining_today": result.remaining_today,
        }

    async def fetch_paid_url(self, url: str, max_amount: int) -> dict:
        """GET `url`, paying an x402 demand of up to `max_amount` (smallest
        units) through Bridle. Text bodies are cut to 20,000 characters;
        for other content only the size is returned."""
        client = self._payments()
        if not url.startswith(("https://", "http://")):
            raise BridleToolError("url must be an http(s) URL.")
        if isinstance(max_amount, bool) or not isinstance(max_amount, int) or max_amount <= 0:
            raise BridleToolError("max_amount must be a positive integer in the token's smallest unit.")
        limit = self._max_response_bytes if max_response_bytes is None else max_response_bytes
        if isinstance(limit, bool) or not isinstance(limit, int) or limit <= 0:
            raise BridleToolError("max_response_bytes must be a positive integer.")
        try:
            result = await client.fetch_async(url, max_amount=max_amount)
        except Exception as exc:
            raise _as_tool_error(exc, during_payment=True) from exc
        response = result.response
        content_length = response.headers.get("content-length")
        if content_length is not None:
            try:
                declared = int(content_length)
            except ValueError:
                declared = None
            if declared is not None and declared > limit:
                raise ResponseTooLargeError(limit, declared)
        if len(response.content) > limit:
            raise ResponseTooLargeError(limit, len(response.content))
        out: dict[str, Any] = {"status_code": response.status_code, "content_type": response.headers.get("content-type")}
        if _is_text(out["content_type"]):
            text = response.text
            out["body"] = text[:MAX_BODY_CHARS]
            out["truncated"] = len(text) > MAX_BODY_CHARS
        else:
            out["body_bytes"] = len(response.content)
        if result.payment is not None:
            p = result.payment
            out["payment"] = {
                "amount": p.requirement["amount"],
                "asset": p.requirement["asset"],
                "pay_to": p.requirement["payTo"],
                "transaction_id": p.transaction_id,
                "contract_tx_hash": p.contract_tx_hash,
                "settlement": p.settlement,
                "remaining_today": p.remaining_today,
            }
        return out

    # -- internals ------------------------------------------------------------------

    def _payments(self) -> BridleClient:
        if self._client is None:
            raise BridleToolError("Payments are not enabled for this agent.")
        return self._client

    def _http(self) -> httpx.AsyncClient:
        if self._http_factory is not None:
            return self._http_factory()
        return httpx.AsyncClient(base_url=self._relay_url, headers=self._headers, timeout=self._timeout)

    async def _relay_get(self, path: str, params: dict[str, Any] | None = None) -> dict:
        try:
            async with self._http() as http:
                for attempt in range(2):
                    try:
                        response = await http.get(path, params=params)
                    except httpx.TimeoutException:
                        if attempt == 1:
                            raise
                        continue
                    if response.status_code != 502 or attempt == 1:
                        break
        except httpx.TimeoutException as exc:
            raise BridleToolError(f"Could not reach the Bridle relay: {type(exc).__name__}.") from exc
        except httpx.HTTPError as exc:
            raise BridleToolError(f"Could not reach the Bridle relay: {type(exc).__name__}.") from exc
        if response.status_code != 200:
            raise BridleToolError(f"Bridle relay answered {response.status_code} for {path}: {response.text[:300]}")
        try:
            return _response_json(response, path)
        except BridleUpstreamError as exc:
            raise BridleToolError(str(exc)) from exc


def run_sync(coro: Coroutine[Any, Any, T]) -> T:
    """Run a tool coroutine from synchronous code, including code that is
    itself called from inside a running event loop (some agent frameworks
    call sync tools that way)."""
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro)
    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(asyncio.run, coro).result()


def _is_text(content_type: str | None) -> bool:
    ct = (content_type or "").lower()
    return ct.startswith("text/") or "json" in ct or "xml" in ct


def _as_tool_error(exc: Exception, *, during_payment: bool) -> Exception:
    """A message the model can act on. Unexpected exceptions are returned
    unchanged, for the adapter to handle by its own rules."""
    if isinstance(exc, BridleRejected):
        return BridleToolError(f"Bridle rejected the payment ({exc.reason}): {exc.message}. Nothing was paid.")
    if isinstance(exc, X402PaymentFailed):
        return BridleToolError(
            f"The API did not accept the payment ({exc}). Bridle already recorded the spend "
            f"(transaction {exc.transaction_id}); do not retry automatically."
        )
    if isinstance(exc, X402Error):
        return BridleToolError(f"Cannot pay this URL: {exc}. Nothing was paid.")
    if isinstance(exc, BridleVerificationError):
        return BridleToolError(f"Refused to sign what the relay returned: {exc}. Nothing was paid.")
    if isinstance(exc, BridleUpstreamError):
        hint = " The payment may or may not have gone through: check list_transactions before retrying." if during_payment else ""
        return BridleToolError(f"Bridle relay error: {exc}.{hint}")
    return exc
