"""
An MCP server that gives an AI agent Bridle-guarded payment tools.

Install with `pip install "bridle-sdk[mcp]"` and run `bridle-mcp` (stdio).
Built on the official MCP Python SDK, version 2 (`mcp.server.MCPServer`).

Configuration comes only from the environment, so secrets never pass
through the model:

    BRIDLE_RELAY_URL            Bridle relay base URL (required)
    BRIDLE_API_KEY              API key for the relay
    BRIDLE_MCP_ENABLE_PAYMENTS  "true" to register the `pay` and
                                `fetch_paid_url` tools (default: off,
                                read-only tools only)
    BRIDLE_AGENT_SECRET_KEY     the agent's Stellar secret (payments only)
    BRIDLE_CONTRACT_ID          pinned Bridle Contract ID (payments only)
    BRIDLE_NETWORK_PASSPHRASE   pinned network passphrase (payments only)

The Bridle contract is the authority on every payment: these tools only
call BridleClient, which verifies what it signs and signs nothing the
contract rejected. MCP tool annotations are hints to the host, not a
security boundary.
"""

from __future__ import annotations

import os
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Annotated, Any, Literal

import httpx
from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import Field

from bridle_sdk.client import API_KEY_HEADER, BridleClient
from bridle_sdk.exceptions import BridleRejected, BridleUpstreamError, BridleVerificationError
from bridle_sdk.x402 import X402Error, X402PaymentFailed

MAX_BODY_CHARS = 20_000
_TRUE = {"1", "true", "yes", "on"}

INSTRUCTIONS = """\
Tools for an AI agent whose spending is limited by a Bridle policy on Stellar.
Amounts are integers in the token's smallest unit (7 decimals for XLM and
USDC: 10000000 = 1.0). Check get_policy before paying: it shows the
allowlist, the per-call maximum, today's remaining budget and the kill
switch. A rejected payment is final for that request; do not retry it with
a split or altered amount to get around the policy."""

READ_ONLY = ToolAnnotations(read_only_hint=True, open_world_hint=True)
SPENDS_MONEY = ToolAnnotations(read_only_hint=False, destructive_hint=True, idempotent_hint=False, open_world_hint=True)


class ConfigError(ValueError):
    """The server's environment is incomplete or unsafe."""


@dataclass(frozen=True)
class MCPSettings:
    relay_url: str
    api_key: str | None = None
    enable_payments: bool = False
    agent_secret_key: str | None = None
    contract_id: str | None = None
    network_passphrase: str | None = None

    @classmethod
    def from_env(cls, env: Mapping[str, str] = os.environ) -> MCPSettings:
        settings = cls(
            relay_url=env.get("BRIDLE_RELAY_URL", "").strip(),
            api_key=env.get("BRIDLE_API_KEY") or None,
            enable_payments=env.get("BRIDLE_MCP_ENABLE_PAYMENTS", "").strip().lower() in _TRUE,
            agent_secret_key=env.get("BRIDLE_AGENT_SECRET_KEY") or None,
            contract_id=env.get("BRIDLE_CONTRACT_ID") or None,
            network_passphrase=env.get("BRIDLE_NETWORK_PASSPHRASE") or None,
        )
        settings.validate()
        return settings

    def validate(self) -> None:
        if not self.relay_url.startswith(("http://", "https://")):
            raise ConfigError("BRIDLE_RELAY_URL must be set to the relay's http(s) URL.")
        if self.enable_payments:
            missing = [
                name
                for name, value in (
                    ("BRIDLE_AGENT_SECRET_KEY", self.agent_secret_key),
                    ("BRIDLE_CONTRACT_ID", self.contract_id),
                    ("BRIDLE_NETWORK_PASSPHRASE", self.network_passphrase),
                )
                if not value
            ]
            if missing:
                raise ConfigError(f"BRIDLE_MCP_ENABLE_PAYMENTS is on, so these must be set: {', '.join(missing)}.")


def build_server(
    settings: MCPSettings,
    *,
    client: BridleClient | None = None,
    http_factory: Callable[[], httpx.AsyncClient] | None = None,
) -> MCPServer:
    """The MCP server. `client` and `http_factory` are injectable for tests."""
    settings.validate()
    headers = {API_KEY_HEADER: settings.api_key} if settings.api_key else {}

    def relay_http() -> httpx.AsyncClient:
        if http_factory is not None:
            return http_factory()
        return httpx.AsyncClient(base_url=settings.relay_url.rstrip("/"), headers=headers, timeout=15)

    async def relay_get(path: str, params: dict[str, Any] | None = None) -> dict:
        try:
            async with relay_http() as http:
                response = await http.get(path, params=params)
        except httpx.HTTPError as exc:
            raise ToolError(f"Could not reach the Bridle relay: {type(exc).__name__}.") from exc
        if response.status_code != 200:
            raise ToolError(f"Bridle relay answered {response.status_code} for {path}: {response.text[:300]}")
        return response.json()

    server = MCPServer("bridle", instructions=INSTRUCTIONS)

    @server.tool(title="Read the spending policy", annotations=READ_ONLY)
    async def get_policy(fresh: bool = False) -> dict:
        """The agent's on-chain Bridle policy: allowlisted destinations, daily
        cap, per-call maximum, kill switch, and today's spend and remaining
        budget. Set fresh=true to bypass the relay's short cache."""
        return await relay_get("/policy", {"fresh": str(fresh).lower()})

    @server.tool(title="Today's spend", annotations=READ_ONLY)
    async def get_spend_summary() -> dict:
        """Total spent, the cap and the remaining budget for the current daily period."""
        return await relay_get("/transactions/summary")

    @server.tool(title="Recent payment attempts", annotations=READ_ONLY)
    async def list_transactions(
        status: Literal["approved", "rejected"] | None = None,
        limit: Annotated[int, Field(ge=1, le=200)] = 20,
    ) -> dict:
        """Recent payment attempts logged by the relay, newest first, with the
        rejection reason for each rejected one."""
        params: dict[str, Any] = {"limit": limit}
        if status:
            params["status"] = status
        return await relay_get("/transactions", params)

    if not settings.enable_payments:
        return server

    if client is None:
        assert settings.agent_secret_key is not None  # checked by validate()
        client = BridleClient(
            relay_url=settings.relay_url,
            agent_secret_key=settings.agent_secret_key,
            api_key=settings.api_key,
            contract_id=settings.contract_id,
            network_passphrase=settings.network_passphrase,
            timeout=60,
        )
    bridle = client

    @server.tool(title="Pay a Stellar address", annotations=SPENDS_MONEY)
    async def pay(
        destination: str,
        amount: Annotated[int, Field(gt=0, description="Smallest units of the token.")],
        token: str = "native",
        resource: str | None = None,
    ) -> dict:
        """Pay `amount` of `token` to `destination` through Bridle. The
        on-chain policy decides; a rejection means nothing was paid.
        `resource` is an optional note recorded with the payment."""
        try:
            result = await bridle.pay_async(destination=destination, amount=amount, token=token, resource=resource)
        except Exception as exc:
            raise _tool_error(exc) from exc
        return {
            "status": result.status,
            "transaction_id": result.transaction_id,
            "payment_tx_hash": result.payment_tx_hash,
            "contract_tx_hash": result.contract_tx_hash,
            "spent_today": result.spent_today,
            "remaining_today": result.remaining_today,
        }

    @server.tool(title="GET a URL, paying x402 if asked", annotations=SPENDS_MONEY)
    async def fetch_paid_url(
        url: str,
        max_amount: Annotated[int, Field(gt=0, description="Most you will pay for this request, in the token's smallest units.")],
    ) -> dict:
        """GET `url`. If it answers HTTP 402 with x402 payment requirements,
        pay through Bridle (never more than max_amount, and only if the
        on-chain policy approves), then return the response."""
        if not url.startswith(("https://", "http://")):
            raise ToolError("url must be an http(s) URL.")
        try:
            result = await bridle.fetch_async(url, max_amount=max_amount)
        except Exception as exc:
            raise _tool_error(exc) from exc
        response = result.response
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

    return server


def _is_text(content_type: str | None) -> bool:
    ct = (content_type or "").lower()
    return ct.startswith("text/") or "json" in ct or "xml" in ct


def _tool_error(exc: Exception) -> Exception:
    """A message the model can act on. Unexpected exceptions pass through
    (the MCP SDK reports them without details and logs the traceback)."""
    if isinstance(exc, BridleRejected):
        return ToolError(f"Bridle rejected the payment ({exc.reason}): {exc.message}. Nothing was paid.")
    if isinstance(exc, X402PaymentFailed):
        return ToolError(
            f"The API did not accept the payment ({exc}). Bridle already recorded the spend "
            f"(transaction {exc.transaction_id}); do not retry automatically."
        )
    if isinstance(exc, X402Error):
        return ToolError(f"Cannot pay this URL: {exc}. Nothing was paid.")
    if isinstance(exc, BridleVerificationError):
        return ToolError(f"Refused to sign what the relay returned: {exc}. Nothing was paid.")
    if isinstance(exc, BridleUpstreamError):
        return ToolError(f"Bridle relay error: {exc}")
    return exc


def main() -> None:
    try:
        settings = MCPSettings.from_env()
    except ConfigError as exc:
        raise SystemExit(f"bridle-mcp: {exc}") from None
    build_server(settings).run()


if __name__ == "__main__":
    main()
