"""
The SDK's local signing step: it signs the entries /relay/prepare returns,
but only after checking they authorize exactly the payment the agent asked
for. A relay that asks for anything else must get a BridleVerificationError
and no signature.

Runs with only the SDK's own dependencies installed (see the `sdk` job in
.github/workflows/ci.yml). The end-to-end variant that goes through the
real backend lives in tests/test_sdk_client.py.
"""

import pytest
from sdk_helpers import TEST_NETWORK_PASSPHRASE, TEST_VALID_UNTIL_LEDGER, build_unsigned_entry
from stellar_sdk import Asset, Keypair, scval
from stellar_sdk import xdr as stellar_xdr
from stellar_sdk.strkey import StrKey

from bridle_sdk import BridleVerificationError
from bridle_sdk.client import CHECK_AND_RECORD_SPEND, TRANSFER, BridleClient, _decode_entry

AGENT = Keypair.random()
DEST = Keypair.random().public_key
ATTACKER = Keypair.random().public_key
NATIVE = Asset.native().contract_id(TEST_NETWORK_PASSPHRASE)
CONTRACT_ID = StrKey.encode_contract(b"\x01" * 32)
AMOUNT = 1000


def _spend_entry(
    *, contract=CONTRACT_ID, function=CHECK_AND_RECORD_SPEND, agent=None, destination=DEST, token=NATIVE, amount=AMOUNT, authorizer=None
):
    agent = agent or AGENT.public_key
    return build_unsigned_entry(
        contract,
        function,
        [scval.to_address(agent), scval.to_address(destination), scval.to_address(token), scval.to_int128(amount)],
        authorizer=authorizer or agent,
    )


def _transfer_entry(*, contract=NATIVE, function=TRANSFER, source=None, destination=DEST, amount=AMOUNT, authorizer=None):
    source = source or AGENT.public_key
    return build_unsigned_entry(
        contract,
        function,
        [scval.to_address(source), scval.to_address(destination), scval.to_int128(amount)],
        authorizer=authorizer or source,
    )


def _prepared(spend=None, transfer=None, passphrase=TEST_NETWORK_PASSPHRASE) -> dict:
    return {
        "network_passphrase": passphrase,
        "spend_valid_until_ledger": TEST_VALID_UNTIL_LEDGER,
        "transfer_valid_until_ledger": TEST_VALID_UNTIL_LEDGER,
        "spend_auth_entry_xdr": spend or _spend_entry(),
        "transfer_auth_entry_xdr": transfer or _transfer_entry(),
    }


def _client(**kwargs) -> BridleClient:
    return BridleClient(relay_url="http://example.invalid", agent_secret_key=AGENT.secret, **kwargs)


def _with_sub_invocation(entry_xdr: str) -> str:
    entry = stellar_xdr.SorobanAuthorizationEntry.from_xdr(entry_xdr)
    nested = stellar_xdr.SorobanAuthorizationEntry.from_xdr(_transfer_entry(destination=ATTACKER, amount=10**12))
    entry.root_invocation.sub_invocations = [nested.root_invocation]
    return entry.to_xdr()


def test_sign_produces_valid_entries_for_the_agent():
    body = _client(contract_id=CONTRACT_ID, network_passphrase=TEST_NETWORK_PASSPHRASE)._sign(
        _prepared(), DEST, str(AMOUNT), "native", None
    )

    spend = _decode_entry(body["spend_auth_entry_xdr"])
    assert spend.contract_id == CONTRACT_ID
    assert spend.function_name == CHECK_AND_RECORD_SPEND
    assert spend.authorizer == AGENT.public_key

    transfer = _decode_entry(body["transfer_auth_entry_xdr"])
    assert transfer.contract_id == NATIVE
    assert transfer.function_name == TRANSFER
    assert transfer.args == [AGENT.public_key, DEST, AMOUNT]
    assert transfer.authorizer == AGENT.public_key


def test_signed_entries_carry_a_signature():
    body = _client()._sign(_prepared(), DEST, str(AMOUNT), "native", None)
    for key in ("spend_auth_entry_xdr", "transfer_auth_entry_xdr"):
        entry = stellar_xdr.SorobanAuthorizationEntry.from_xdr(body[key])
        assert entry.credentials.address_v2.signature.type != stellar_xdr.SCValType.SCV_VOID


def test_non_native_token_is_matched_by_contract_id():
    token = StrKey.encode_contract(b"\x02" * 32)
    prepared = _prepared(spend=_spend_entry(token=token), transfer=_transfer_entry(contract=token))
    _client()._sign(prepared, DEST, str(AMOUNT), token, None)


@pytest.mark.parametrize(
    "prepared",
    [
        pytest.param(_prepared(transfer=_transfer_entry(destination=ATTACKER)), id="transfer-to-other-destination"),
        pytest.param(_prepared(transfer=_transfer_entry(amount=AMOUNT * 1000)), id="transfer-larger-amount"),
        pytest.param(_prepared(transfer=_transfer_entry(contract=StrKey.encode_contract(b"\x03" * 32))), id="transfer-other-token"),
        pytest.param(_prepared(transfer=_transfer_entry(function="approve")), id="transfer-other-function"),
        pytest.param(_prepared(transfer=_with_sub_invocation(_transfer_entry())), id="transfer-nested-authorization"),
        pytest.param(_prepared(spend=_spend_entry(destination=ATTACKER)), id="spend-other-destination"),
        pytest.param(_prepared(spend=_spend_entry(amount=1)), id="spend-smaller-amount"),
        pytest.param(_prepared(spend=_spend_entry(function="add_agent")), id="spend-other-function"),
        pytest.param(_prepared(spend=_with_sub_invocation(_spend_entry())), id="spend-nested-authorization"),
        pytest.param(_prepared(spend="not-xdr"), id="spend-undecodable"),
    ],
)
def test_tampered_entries_are_refused_before_signing(prepared):
    with pytest.raises(BridleVerificationError):
        _client()._sign(prepared, DEST, str(AMOUNT), "native", None)


def test_entry_for_another_signer_is_refused():
    other = Keypair.random().public_key
    with pytest.raises(BridleVerificationError):
        _client()._sign(_prepared(transfer=_transfer_entry(authorizer=other)), DEST, str(AMOUNT), "native", None)


def test_pinned_contract_id_is_enforced():
    other_contract = StrKey.encode_contract(b"\x04" * 32)
    prepared = _prepared(spend=_spend_entry(contract=other_contract))

    _client()._sign(prepared, DEST, str(AMOUNT), "native", None)  # unpinned: transfer is still checked, contract isn't
    with pytest.raises(BridleVerificationError, match="contract"):
        _client(contract_id=CONTRACT_ID)._sign(prepared, DEST, str(AMOUNT), "native", None)


def test_pinned_network_is_enforced():
    with pytest.raises(BridleVerificationError, match="network"):
        _client(network_passphrase="Public Global Stellar Network ; September 2015")._sign(_prepared(), DEST, str(AMOUNT), "native", None)
