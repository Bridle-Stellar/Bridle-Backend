"""
x402 (HTTP 402) payments through Bridle's policy. See the backend's
docs/X402_DESIGN.md for the protocol sources and the trust model.

Implements the client side of x402 v2 with the Stellar "exact" scheme:
  - 402 + `PAYMENT-REQUIRED` header: standard base64 of a JSON PaymentRequired
  - retry with `PAYMENT-SIGNATURE`: standard base64 of a JSON PaymentPayload,
    whose payload is {"transaction": <base64 TransactionEnvelope XDR>}
  - `PAYMENT-RESPONSE` on the reply: base64 JSON settlement result

Only this module's pure functions live here; BridleClient.fetch() wires
them to HTTP.
"""

from __future__ import annotations

import base64
import binascii
import json
import re
from dataclasses import dataclass
from typing import Any

from stellar_sdk import Address, Keypair, scval
from stellar_sdk import xdr as stellar_xdr
from stellar_sdk.auth import authorize_entry

from bridle_sdk.exceptions import BridleVerificationError
from bridle_sdk.models import X402Payment

X402_VERSION = 2
HEADER_PAYMENT_REQUIRED = "PAYMENT-REQUIRED"
HEADER_PAYMENT_SIGNATURE = "PAYMENT-SIGNATURE"
HEADER_PAYMENT_RESPONSE = "PAYMENT-RESPONSE"
SCHEME_EXACT = "exact"
_TX_HASH_RE = re.compile(r"^[0-9a-fA-F]{64}$")

_NETWORKS = {
    "Test SDF Network ; September 2015": "stellar:testnet",
    "Public Global Stellar Network ; September 2015": "stellar:pubnet",
}


class X402Error(Exception):
    """The paid API's 402 could not be used: malformed, unsupported, or no
    requirement this client can pay. Nothing was signed or paid."""


class X402PaymentFailed(Exception):
    """A payment was sent but the server did not deliver the resource (it
    answered 402 again or reported settlement failure). The spend may
    already be recorded on-chain by Bridle; see docs/X402_DESIGN.md."""

    def __init__(self, message: str, status_code: int, settlement: dict | None, transaction_id: str | None):
        super().__init__(message)
        self.status_code = status_code
        self.settlement = settlement
        self.transaction_id = transaction_id


@dataclass
class X402Payment:
    """What paying cost and where it is recorded."""

    requirement: dict
    transaction_id: str  # Bridle log row
    contract_tx_hash: str | None  # on-chain check_and_record_spend
    settlement: dict | None = None  # decoded PAYMENT-RESPONSE, if the server sent one
    settlement_tx_hash: str | None = None  # normalized settlement hash reported back to Bridle
    spent_today: float | None = None
    remaining_today: float | None = None
    resource_url: str | None = None


@dataclass
class FetchResult:
    """The final response from BridleClient.fetch(), and the payment made for it, if any."""

    response: Any  # httpx.Response of the final request
    payment: X402Payment | None = None  # None when no payment was needed


def network_for(passphrase: str) -> str:
    """The x402 network identifier (e.g. "stellar:testnet") for a Stellar
    network passphrase. Raises X402Error if it is not a known network."""
    try:
        return _NETWORKS[passphrase]
    except KeyError as exc:
        raise X402Error(f"No x402 network identifier is known for network passphrase {passphrase!r}.") from exc


def b64_json_decode(value: str, what: str) -> dict:
    """Decode a base64-encoded JSON object. Raises X402Error, naming `what`,
    if `value` is anything else."""
    try:
        data = json.loads(base64.b64decode(value, validate=True))
    except (binascii.Error, ValueError, UnicodeDecodeError) as exc:
        raise X402Error(f"{what} is not base64-encoded JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise X402Error(f"{what} must be a JSON object.")
    return data


def b64_json_encode(data: dict) -> str:
    """Encode `data` as compact JSON in standard base64, as x402 headers require."""
    return base64.b64encode(json.dumps(data, separators=(",", ":")).encode("utf-8")).decode("ascii")


def parse_payment_required(headers: Any) -> dict:
    """The PaymentRequired object from a 402 response's headers. Raises
    X402Error if it is missing, malformed, or not x402 v2."""
    raw = headers.get(HEADER_PAYMENT_REQUIRED)
    if not raw:
        raise X402Error(f"Server answered 402 without a {HEADER_PAYMENT_REQUIRED} header; only x402 v2 is supported.")
    required = b64_json_decode(raw, HEADER_PAYMENT_REQUIRED)
    if required.get("x402Version") != X402_VERSION:
        raise X402Error(f"Unsupported x402Version {required.get('x402Version')!r}; this client speaks version {X402_VERSION}.")
    if not isinstance(required.get("accepts"), list) or not required["accepts"]:
        raise X402Error("PaymentRequired has no `accepts` entries.")
    return required


def select_requirement(required: dict, network: str, max_amount: int | None = None) -> dict:
    """First `accepts` entry this client can pay: exact scheme, our network,
    sponsored fees, a contract asset, and well-formed fields."""
    reasons = []
    for req in required["accepts"]:
        if not isinstance(req, dict):
            continue
        if req.get("scheme") != SCHEME_EXACT or req.get("network") != network:
            reasons.append(f"{req.get('scheme')}/{req.get('network')}")
            continue
        if not (req.get("extra") or {}).get("areFeesSponsored"):
            reasons.append("fees not sponsored")
            continue
        try:
            amount = int(req["amount"])
            pay_to, asset, timeout = str(req["payTo"]), str(req["asset"]), int(req["maxTimeoutSeconds"])
            Address(pay_to)
            Address(asset)
        except (KeyError, TypeError, ValueError) as exc:
            raise X402Error(f"Malformed payment requirement: {exc!r}") from exc
        if amount <= 0 or timeout <= 0 or not asset.startswith("C"):
            raise X402Error("Malformed payment requirement: amount and maxTimeoutSeconds must be positive and asset a contract.")
        if max_amount is not None and amount > max_amount:
            reasons.append(f"amount {amount} above max_amount {max_amount}")
            continue
        return req
    raise X402Error(f"No payable requirement for {SCHEME_EXACT} on {network} (offered: {', '.join(reasons) or 'none'}).")


def sign_payment_transaction(
    prepared: dict,
    requirement: dict,
    agent: Keypair,
) -> str:
    """Verify the relay-built x402 transaction pays exactly `requirement`
    from this agent, then sign its one authorization entry. Returns the
    unsigned TransactionEnvelope XDR carrying the signed entry."""
    passphrase = prepared["network_passphrase"]
    try:
        envelope = stellar_xdr.TransactionEnvelope.from_xdr(prepared["payment_transaction_xdr"])
    except Exception as exc:
        raise BridleVerificationError(f"Relay returned an undecodable payment transaction: {exc}") from exc
    if envelope.type != stellar_xdr.EnvelopeType.ENVELOPE_TYPE_TX or envelope.v1 is None:
        raise BridleVerificationError("Payment transaction is not a v1 transaction envelope.")
    if envelope.v1.signatures:
        raise BridleVerificationError("Payment transaction is already signed; x402 requires an unsigned envelope.")

    tx = envelope.v1.tx
    if Address.from_xdr_sc_address(_muxed_to_sc(tx.source_account)).address == agent.public_key:
        raise BridleVerificationError("Payment transaction uses the agent as source account; refusing (see docs/X402_DESIGN.md).")
    if len(tx.operations) != 1:
        raise BridleVerificationError("Payment transaction must have exactly one operation.")
    op = tx.operations[0]
    if op.source_account is not None or op.body.type != stellar_xdr.OperationType.INVOKE_HOST_FUNCTION:
        raise BridleVerificationError("Payment operation must be a plain invokeHostFunction.")
    invoke = op.body.invoke_host_function_op
    if invoke.host_function.type != stellar_xdr.HostFunctionType.HOST_FUNCTION_TYPE_INVOKE_CONTRACT:
        raise BridleVerificationError("Payment operation must invoke a contract.")

    from bridle_sdk.client import TRANSFER, _decode_entry  # local import: client imports this module

    expected = (requirement["asset"], TRANSFER, [agent.public_key, requirement["payTo"], int(requirement["amount"])])
    call = invoke.host_function.invoke_contract
    actual = (
        Address.from_xdr_sc_address(call.contract_address).address,
        call.function_name.sc_symbol.decode(),
        [_plain(scval.to_native(a)) for a in call.args],
    )
    if actual != expected:
        raise BridleVerificationError(f"Payment operation does not match the 402 requirement: {actual}")
    if len(invoke.auth) != 1:
        raise BridleVerificationError("Payment operation must carry exactly one authorization entry.")
    if invoke.auth[0].to_xdr() != prepared["payment_auth_entry_xdr"]:
        raise BridleVerificationError("Payment authorization entry differs from the one inside the transaction.")
    entry = _decode_entry(prepared["payment_auth_entry_xdr"])
    if (entry.contract_id, entry.function_name, entry.args, entry.authorizer) != (*expected, agent.public_key):
        raise BridleVerificationError(f"Payment authorization entry does not match the 402 requirement: {entry}")

    # The relay caps this at ceil(maxTimeoutSeconds / 5) ledgers ahead; the
    # facilitator independently refuses entries that live longer.
    signed = authorize_entry(prepared["payment_auth_entry_xdr"], agent, int(prepared["payment_valid_until_ledger"]), passphrase)
    invoke.auth[0] = signed
    return envelope.to_xdr()


def build_payment_payload(required: dict, requirement: dict, transaction_xdr: str) -> dict:
    """The PaymentPayload to send in the PAYMENT-SIGNATURE header, for the
    chosen `requirement` and the transaction that pays it."""
    payload: dict = {"x402Version": X402_VERSION, "accepted": requirement, "payload": {"transaction": transaction_xdr}}
    if "resource" in required:
        payload["resource"] = required["resource"]
    return payload


def parse_settlement(headers: Any) -> dict | None:
    """The settlement result from the PAYMENT-RESPONSE header, or None if the
    server sent none. An undecodable header is returned, cut to 200
    characters, as {"unparseable": ...} rather than raising."""
    raw = headers.get(HEADER_PAYMENT_RESPONSE)
    if not raw:
        return None
    try:
        return b64_json_decode(raw, HEADER_PAYMENT_RESPONSE)
    except X402Error:
        return {"unparseable": raw[:200]}


def settlement_tx_hash(settlement: dict | None) -> str | None:
    """The normalized Stellar transaction hash from a decoded PAYMENT-RESPONSE,
    or None if the response is missing it or it is not a 64-character hex hash."""
    if not isinstance(settlement, dict):
        return None
    value = settlement.get("transaction")
    if not isinstance(value, str) or _TX_HASH_RE.fullmatch(value) is None:
        return None
    return value.lower()


def _muxed_to_sc(muxed: stellar_xdr.MuxedAccount) -> stellar_xdr.SCAddress:
    ed25519 = muxed.ed25519 if muxed.ed25519 is not None else muxed.med25519.ed25519
    return Address(Keypair.from_raw_ed25519_public_key(ed25519.uint256).public_key).to_xdr_sc_address()


def _plain(value: Any) -> Any:
    return value.address if isinstance(value, Address) else value
