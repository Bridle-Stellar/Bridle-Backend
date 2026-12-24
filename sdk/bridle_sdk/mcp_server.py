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

import json
import os
from collections.abc import Callable, Coroutine, Mapping
from dataclasses import dataclass
from typing import Annotated, Any, Literal

import httpx
from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ResourceError, ToolError
from mcp.types import ToolAnnotations
from pydantic import Field

from bridle_sdk.client import BridleClient
from bridle_sdk.tools import DESCRIPTIONS, MAX_PAGE, BridleToolError, BridleTools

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
    """The server's configuration. The module docstring lists the environment variables."""

    relay_url: str
    api_key: str | None = None
    enable_payments: bool = False
    agent_secret_key: str | None = None
    contract_id: str | None = None
    network_passphrase: str | None = None

    @classmethod
    def from_env(cls, env: Mapping[str, str] = os.environ) -> MCPSettings:
        """Read and validate the settings. Raises ConfigError if they are incomplete."""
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
        """Raise ConfigError unless the relay URL is http(s) and, when payments
        are on, the agent key, contract and network are all set."""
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
    if settings.enable_payments and client is None:
        assert settings.agent_secret_key is not None  # checked by validate()
        client = BridleClient(
            relay_url=settings.relay_url,
            agent_secret_key=settings.agent_secret_key,
            api_key=settings.api_key,
            contract_id=settings.contract_id,
            network_passphrase=settings.network_passphrase,
            timeout=60,
        )
    tools = BridleTools(
        settings.relay_url,
        api_key=settings.api_key,
        client=client if settings.enable_payments else None,
        http_factory=http_factory,
    )
    server = MCPServer("bridle", instructions=INSTRUCTIONS)

    @server.tool(title="Read the spending policy", description=DESCRIPTIONS["get_policy"], annotations=READ_ONLY)
    async def get_policy(fresh: bool = False) -> dict:
        return await _call(tools.get_policy(fresh))

    @server.tool(title="Today's spend", description=DESCRIPTIONS["get_spend_summary"], annotations=READ_ONLY)
    async def get_spend_summary() -> dict:
        return await _call(tools.get_spend_summary())

    @server.tool(title="Recent payment attempts", description=DESCRIPTIONS["list_transactions"], annotations=READ_ONLY)
    async def list_transactions(
        status: Literal["approved", "rejected"] | None = None,
        limit: Annotated[int, Field(ge=1, le=MAX_PAGE)] = 20,
    ) -> dict:
        return await _call(tools.list_transactions(status, limit))

    @server.resource(
        "bridle://status",
        name="status",
        title="Current Bridle spending status",
        description="Current on-chain spending policy, kill switch state, and today's remaining budget.",
        mime_type="application/json",
    )
    async def status_resource() -> str:
        try:
            return json.dumps(await tools.get_policy())
        except BridleToolError as exc:
            raise ResourceError(str(exc)) from exc

    if not tools.payments_enabled:
        return server

    @server.tool(title="Pay a Stellar address", description=DESCRIPTIONS["pay"], annotations=SPENDS_MONEY)
    async def pay(
        destination: str,
        amount: Annotated[int, Field(gt=0, description="Smallest units of the token.")],
        token: str = "native",
        resource: Annotated[str | None, Field(description="Optional note recorded with the payment.")] = None,
    ) -> dict:
        return await _call(tools.pay(destination, amount, token, resource))

    @server.tool(title="GET a URL, paying x402 if asked", description=DESCRIPTIONS["fetch_paid_url"], annotations=SPENDS_MONEY)
    async def fetch_paid_url(
        url: str,
        max_amount: Annotated[int, Field(gt=0, description="Most you will pay for this request, in the token's smallest units.")],
    ) -> dict:
        return await _call(tools.fetch_paid_url(url, max_amount))

    return server


async def _call(coro: Coroutine[Any, Any, dict]) -> dict:
    try:
        return await coro
    except BridleToolError as exc:
        raise ToolError(str(exc)) from exc


def main() -> None:
    """Entry point of the `bridle-mcp` command: serve over stdio, configured from the environment."""
    try:
        settings = MCPSettings.from_env()
    except ConfigError as exc:
        raise SystemExit(f"bridle-mcp: {exc}") from None
    build_server(settings).run()


if __name__ == "__main__":
    main()
