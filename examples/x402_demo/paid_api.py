"""
A tiny x402-protected API, for the Bridle x402 demo. TESTNET ONLY.

GET /weather costs PRICE (smallest units of ASSET) per call. Without a
`PAYMENT-SIGNATURE` header it answers 402 with x402 v2 requirements in the
`PAYMENT-REQUIRED` header. With one, it asks the facilitator to verify and
settle the payment (POST {FACILITATOR_URL}/verify and /settle, as the x402
v2 spec defines), and serves the data only if settlement succeeds.

    uvicorn paid_api:app --port 9000      (from this directory)

Settings come from the environment (see .env.example). This file is a demo,
not a production paywall: no replay cache, no persistence.
"""

from __future__ import annotations

import base64
import json
import os

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

NETWORK = "stellar:testnet"
PAY_TO = os.environ.get("DEMO_PAY_TO", "")
ASSET = os.environ.get("DEMO_ASSET", "")  # SEP-41 contract, e.g. testnet USDC
PRICE = os.environ.get("DEMO_PRICE", "10000")
FACILITATOR_URL = os.environ.get("FACILITATOR_URL", "").rstrip("/")
# Optional "Header-Name: value" your facilitator needs (e.g. an API key).
FACILITATOR_AUTH_HEADER = os.environ.get("FACILITATOR_AUTH_HEADER", "")

app = FastAPI(title="x402 demo paid API (testnet)")


def _b64(obj: dict) -> str:
    return base64.b64encode(json.dumps(obj).encode()).decode()


def _requirements(url: str) -> tuple[dict, dict]:
    requirement = {
        "scheme": "exact",
        "network": NETWORK,
        "amount": PRICE,
        "asset": ASSET,
        "payTo": PAY_TO,
        "maxTimeoutSeconds": 60,
        "extra": {"areFeesSponsored": True},
    }
    required = {
        "x402Version": 2,
        "resource": {"url": url, "description": "Today's weather", "mimeType": "application/json"},
        "accepts": [requirement],
    }
    return required, requirement


def _facilitator_headers() -> dict:
    if ":" not in FACILITATOR_AUTH_HEADER:
        return {}
    name, value = FACILITATOR_AUTH_HEADER.split(":", 1)
    return {name.strip(): value.strip()}


@app.get("/weather")
async def weather(request: Request) -> JSONResponse:
    required, requirement = _requirements(str(request.url))
    signature = request.headers.get("PAYMENT-SIGNATURE")
    if not signature:
        return JSONResponse({}, status_code=402, headers={"PAYMENT-REQUIRED": _b64(required)})

    payload = json.loads(base64.b64decode(signature))
    body = {"x402Version": 2, "paymentPayload": payload, "paymentRequirements": requirement}
    async with httpx.AsyncClient(timeout=60, headers=_facilitator_headers()) as http:
        verified = (await http.post(f"{FACILITATOR_URL}/verify", json=body)).json()
        if not verified.get("isValid"):
            failure = {"success": False, "errorReason": verified.get("invalidReason", "invalid"), "network": NETWORK}
            return JSONResponse({}, status_code=402, headers={"PAYMENT-REQUIRED": _b64(required), "PAYMENT-RESPONSE": _b64(failure)})
        settled = (await http.post(f"{FACILITATOR_URL}/settle", json=body)).json()

    if not settled.get("success"):
        return JSONResponse({}, status_code=402, headers={"PAYMENT-REQUIRED": _b64(required), "PAYMENT-RESPONSE": _b64(settled)})
    return JSONResponse(
        {"city": "Lagos", "forecast": "sunny", "paid_tx": settled.get("transaction")}, headers={"PAYMENT-RESPONSE": _b64(settled)}
    )
