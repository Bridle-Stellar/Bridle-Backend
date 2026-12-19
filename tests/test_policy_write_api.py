"""
Argument encoding and unsigned-only security guarantees of the policy write
proxy, checked against the function signatures in Bridle-Contract's
docs/INTERFACE.md ("Functions").
"""

import pytest
from stellar_sdk import Account, Keypair, TransactionEnvelope
from stellar_sdk import xdr as stellar_xdr

from app.config import Settings
from app.main import app
from app.services.soroban_client import SorobanContractClient
from tests.conftest import TEST_NETWORK_PASSPHRASE, make_settings

OWNER = Keypair.random().public_key
PENDING_OWNER = Keypair.random().public_key
AGENT = Keypair.random().public_key
DEST = Keypair.random().public_key


@pytest.fixture
def built(fake_client):
    """Records what the router asks the client to build instead of calling RPC."""
    calls = []

    async def build_owner_invocation_xdr(function_name, parameters, owner_public_key):
        calls.append((function_name, parameters, owner_public_key))
        return "AAAA"

    fake_client.build_owner_invocation_xdr = build_owner_invocation_xdr
    return calls


async def test_allowlist_category_is_encoded_as_symbol(client, built):
    response = await client.post("/policy/allowlist/add", json={"destination": DEST, "category": "compute", "owner_public_key": OWNER})

    assert response.status_code == 200
    [(function_name, (destination, category), owner)] = built
    assert function_name == "add_allowlist_entry"
    assert destination.type == stellar_xdr.SCValType.SCV_ADDRESS
    assert category.type == stellar_xdr.SCValType.SCV_SYMBOL  # contract signature: category: Symbol
    assert category.sym.sc_symbol == b"compute"
    assert owner == OWNER


@pytest.mark.parametrize("category", ["", "has space", "dash-ed", "x" * 33])
async def test_allowlist_category_must_be_a_valid_symbol(client, built, category):
    response = await client.post("/policy/allowlist/add", json={"destination": DEST, "category": category, "owner_public_key": OWNER})

    assert response.status_code == 422
    assert built == []


async def test_caps_are_encoded_as_i128(client, built):
    await client.post("/policy/daily-cap", json={"daily_cap": "10000000000", "owner_public_key": OWNER})
    await client.post("/policy/per-call-max", json={"per_call_max": "3000000000", "owner_public_key": OWNER})

    assert [(name, [p.type for p in params]) for name, params, _ in built] == [
        ("update_daily_cap", [stellar_xdr.SCValType.SCV_I128]),
        ("update_per_call_max", [stellar_xdr.SCValType.SCV_I128]),
    ]


class _FakePrepareServer:
    """Minimal SorobanServerAsync double for build_owner_invocation_xdr."""

    async def load_account(self, account_id: str) -> Account:
        return Account(account_id, sequence=100)

    async def prepare_transaction(self, tx: TransactionEnvelope) -> TransactionEnvelope:
        return tx

    async def close(self) -> None:
        pass


@pytest.mark.parametrize(
    ("path", "payload", "expected_source"),
    [
        ("/policy/daily-cap", {"daily_cap": "10000000000", "owner_public_key": OWNER}, OWNER),
        ("/policy/per-call-max", {"per_call_max": "3000000000", "owner_public_key": OWNER}, OWNER),
        ("/policy/allowlist/add", {"destination": DEST, "category": "compute", "owner_public_key": OWNER}, OWNER),
        ("/policy/allowlist/remove", {"destination": DEST, "owner_public_key": OWNER}, OWNER),
        ("/policy/agents/add", {"agent": AGENT, "owner_public_key": OWNER}, OWNER),
        ("/policy/agents/remove", {"agent": AGENT, "owner_public_key": OWNER}, OWNER),
        ("/policy/kill-switch", {"active": True, "owner_public_key": OWNER}, OWNER),
        ("/policy/ownership/transfer", {"new_owner": PENDING_OWNER, "owner_public_key": OWNER}, OWNER),
        ("/policy/ownership/accept", {"pending_owner_public_key": PENDING_OWNER}, PENDING_OWNER),
    ],
)
async def test_all_policy_write_endpoints_return_unsigned_xdr_only(client, path, payload, expected_source):
    """Every policy write endpoint must return an unsigned TransactionEnvelope
    with zero signatures, even when the backend has a relayer_secret_key set."""
    relayer = Keypair.random()
    real_client = SorobanContractClient(make_settings(relayer_secret_key=relayer.secret))
    real_client._server = _FakePrepareServer()  # type: ignore[assignment]
    app.state.soroban_client = real_client

    response = await client.post(path, json=payload)

    assert response.status_code == 200
    body = response.json()
    assert body["network_passphrase"] == TEST_NETWORK_PASSPHRASE

    envelope = TransactionEnvelope.from_xdr(body["xdr"], TEST_NETWORK_PASSPHRASE)
    assert envelope.signatures == []
    assert envelope.transaction.source.account_id == expected_source
    assert envelope.transaction.source.account_id != relayer.public_key


def test_config_has_no_owner_secret_key_setting():
    """The backend must never define a config setting that holds an owner secret key."""
    field_names = set(Settings.model_fields.keys())

    owner_secret_fields = [
        name for name in field_names if "owner" in name.lower() and any(tok in name.lower() for tok in ("secret", "key", "seed", "priv"))
    ]
    assert owner_secret_fields == []

    # The only Stellar secret key setting permitted on Settings is relayer_secret_key.
    secret_fields = [name for name in field_names if "secret" in name.lower()]
    assert secret_fields == ["relayer_secret_key"]
