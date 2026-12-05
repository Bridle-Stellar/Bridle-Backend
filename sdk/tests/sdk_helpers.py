"""Test helpers that depend only on the SDK's own dependencies (stellar-sdk).

These tests run in a CI job that installs nothing but `bridle-sdk` and
pytest, so nothing here may import from the backend's `app` package.
"""

from __future__ import annotations

from stellar_sdk import Address
from stellar_sdk import xdr as stellar_xdr

TEST_NETWORK_PASSPHRASE = "Test SDF Network ; September 2015"
TEST_VALID_UNTIL_LEDGER = 1_000_000


def build_unsigned_entry(contract_id: str, function_name: str, args: list, authorizer: str) -> str:
    """An unsigned SorobanAuthorizationEntry, shaped like the ones a real
    simulate_transaction call returns in `results[0].auth`."""
    invoked = stellar_xdr.InvokeContractArgs(
        contract_address=Address(contract_id).to_xdr_sc_address(),
        function_name=stellar_xdr.SCSymbol(function_name.encode()),
        args=args,
    )
    function = stellar_xdr.SorobanAuthorizedFunction(
        type=stellar_xdr.SorobanAuthorizedFunctionType.SOROBAN_AUTHORIZED_FUNCTION_TYPE_CONTRACT_FN,
        contract_fn=invoked,
    )
    invocation = stellar_xdr.SorobanAuthorizedInvocation(function=function, sub_invocations=[])
    address_credentials = stellar_xdr.SorobanAddressCredentials(
        address=Address(authorizer).to_xdr_sc_address(),
        nonce=stellar_xdr.Int64(42),
        signature_expiration_ledger=stellar_xdr.Uint32(0),
        signature=stellar_xdr.SCVal(type=stellar_xdr.SCValType.SCV_VOID),
    )
    credentials = stellar_xdr.SorobanCredentials(
        type=stellar_xdr.SorobanCredentialsType.SOROBAN_CREDENTIALS_ADDRESS_V2,
        address_v2=address_credentials,
    )
    return stellar_xdr.SorobanAuthorizationEntry(root_invocation=invocation, credentials=credentials).to_xdr()


def build_payment_transaction(
    asset: str, agent: str, pay_to: str, amount: int, *, source: str | None = None, extra_op: bool = False
) -> tuple[str, str]:
    """An x402 payment transaction as the relay's /relay/x402/prepare returns
    it: one transfer(agent, pay_to, amount) on `asset`, its unsigned auth
    entry inside, unsigned envelope. Returns (envelope_xdr, entry_xdr)."""
    from stellar_sdk import Account, Keypair, TransactionBuilder, scval

    entry_xdr = build_unsigned_entry(
        asset, "transfer", [scval.to_address(agent), scval.to_address(pay_to), scval.to_int128(amount)], authorizer=agent
    )
    entry = stellar_xdr.SorobanAuthorizationEntry.from_xdr(entry_xdr)
    builder = TransactionBuilder(Account(source or Keypair.random().public_key, 0), TEST_NETWORK_PASSPHRASE, base_fee=100)
    builder.append_invoke_contract_function_op(
        contract_id=asset,
        function_name="transfer",
        parameters=[scval.to_address(agent), scval.to_address(pay_to), scval.to_int128(amount)],
        auth=[entry],
    )
    if extra_op:
        builder.append_bump_sequence_op(1)
    return builder.set_timeout(60).build().to_xdr(), entry_xdr
