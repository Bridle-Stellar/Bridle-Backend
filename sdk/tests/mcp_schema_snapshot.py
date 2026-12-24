"""Generate and verify the MCP tool schema snapshot."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

from mcp import Client
from tool_fakes import RELAY, FakeBridle, Relay

from bridle_sdk.mcp_server import MCPSettings, build_server

SNAPSHOT_PATH = Path(__file__).parent / "fixtures" / "mcp_tool_schemas.json"


async def collect_tool_schemas() -> dict[str, list[dict[str, Any]]]:
    settings = {
        "read_only": (MCPSettings(relay_url=RELAY), None),
        "payments_enabled": (
            MCPSettings(
                relay_url=RELAY,
                enable_payments=True,
                agent_secret_key="S-not-used-by-the-fake",
                contract_id="C-pinned",
                network_passphrase="Test SDF Network ; September 2015",
            ),
            FakeBridle(),
        ),
    }
    snapshot = {}
    for mode, (server_settings, client) in settings.items():
        server = build_server(server_settings, client=client, http_factory=Relay().factory())
        async with Client(server) as session:
            tools = sorted((await session.list_tools()).tools, key=lambda tool: tool.name)
            snapshot[mode] = [tool.model_dump(mode="json", by_alias=True, exclude_none=True) for tool in tools]
    return snapshot


def main() -> None:
    snapshot = asyncio.run(collect_tool_schemas())
    SNAPSHOT_PATH.parent.mkdir(parents=True, exist_ok=True)
    SNAPSHOT_PATH.write_text(json.dumps(snapshot, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(f"Updated {SNAPSHOT_PATH}")


if __name__ == "__main__":
    main()
