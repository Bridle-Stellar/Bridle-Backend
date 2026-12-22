"""Minimal Soroban RPC stub for the Docker smoke test.

GET /ready calls getNetwork and fails when its passphrase is not the
configured NETWORK_PASSPHRASE, so the container needs an RPC endpoint that
answers without touching a real network. This serves getNetwork and answers
every other method with a JSON-RPC error, so a request the stub does not
support fails loudly instead of hanging.

Usage: python scripts/stub_soroban_rpc.py [--port 18000]
"""

from __future__ import annotations

import argparse
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

DEFAULT_PASSPHRASE = "Test SDF Network ; September 2015"
PROTOCOL_VERSION = 22


class StubHandler(BaseHTTPRequestHandler):
    passphrase = DEFAULT_PASSPHRASE

    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length") or 0)
        try:
            request: dict[str, Any] = json.loads(self.rfile.read(length) or b"{}")
        except json.JSONDecodeError:
            self._reply({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}})
            return

        method = request.get("method")
        if method == "getNetwork":
            result = {"friendbotUrl": None, "passphrase": self.passphrase, "protocolVersion": PROTOCOL_VERSION}
            self._reply({"jsonrpc": "2.0", "id": request.get("id"), "result": result})
        else:
            error = {"code": -32601, "message": f"Method not found: {method}"}
            self._reply({"jsonrpc": "2.0", "id": request.get("id"), "error": error})

    def _reply(self, body: dict[str, Any]) -> None:
        payload = json.dumps(body).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default="127.0.0.1", help="Address to bind (default: 127.0.0.1).")
    parser.add_argument("--port", type=int, default=18000, help="Port to bind (default: 18000).")
    parser.add_argument("--passphrase", default=DEFAULT_PASSPHRASE, help="Network passphrase getNetwork reports.")
    args = parser.parse_args()

    StubHandler.passphrase = args.passphrase
    server = ThreadingHTTPServer((args.host, args.port), StubHandler)
    print(f"stub Soroban RPC listening on http://{args.host}:{args.port}", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
