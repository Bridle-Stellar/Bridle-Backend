"""
SorobanContractClient.preview_spend: the contract call it builds and the
outcome it decodes. Only the RPC round trip is faked (a recording stand-in
for SorobanServerAsync), so the real transaction building and ScVal decoding
run; the result values are the recorded testnet ones in tests/fixtures/.
"""

import pytest
from stellar_sdk import Address, scval
from stellar_sdk import xdr as stellar_xdr

from app.config import Settings
from app.services.soroban_client import SorobanContractClient, SpendOutcome
from tests.fixtures import testnet_interface as real

AMOUNT = 1_000_000


class _FakeSimulationResult:
    def __init__(self, xdr: str) -> None:
        self.xdr = xdr


class _FakeSimulation:
    error = None

    def __init__(self, xdr: str) -> None:
        self.results = [_FakeSimulationResult(xdr)]


class _RecordingServer:
    """Stands in for SorobanServerAsync: records the transaction it was asked
    to simulate, and returns a recorded testnet return value."""

    def __init__(self, return_value: stellar_xdr.SCVal) -> None:
        self._return_value = return_value
        self.simulated: list = []

    async def simulate_transaction(self, transaction):
        self.simulated.append(transaction)
        return _FakeSimulation(self._return_value.to_xdr())


def _return_value(meta_xdr: str) -> stellar_xdr.SCVal:
    meta = stellar_xdr.TransactionMeta.from_xdr(meta_xdr)
    body = meta.v4 or meta.v3
    assert body is not None and body.soroban_meta is not None and body.soroban_meta.return_value is not None
    return body.soroban_meta.return_value


def _client(return_value: stellar_xdr.SCVal) -> tuple[SorobanContractClient, _RecordingServer]:
    client = SorobanContractClient(Settings(bridle_contract_id=real.CONTRACT_ID))
    server = _RecordingServer(return_value)
    client._server = server  # type: ignore[assignment]
    return client, server


@pytest.mark.parametrize(
    ("meta", "expected"),
    [
        (real.META_SPEND_APPROVED, SpendOutcome(approved=True, spent_today=500_000_000, remaining_today=9_500_000_000)),
        (real.META_SPEND_REJECTED, SpendOutcome(approved=False, reason="ExceedsPerCallMax")),
    ],
)
async def test_preview_spend_asks_the_contract_for_the_requested_spend(meta, expected):
    client, server = _client(_return_value(meta))

    outcome = await client.preview_spend(real.AGENT, real.MERCHANT, real.TOKEN, AMOUNT)

    [transaction] = server.simulated
    [operation] = transaction.transaction.operations
    invoked = operation.host_function.invoke_contract
    assert invoked.function_name.sc_symbol.decode() == "preview_spend"
    assert Address.from_xdr_sc_address(invoked.contract_address).address == real.CONTRACT_ID
    args = [scval.to_native(arg) for arg in invoked.args]
    assert [args[0].address, args[1].address, args[2].address, args[3]] == [real.AGENT, real.MERCHANT, real.TOKEN, AMOUNT]
    assert outcome == expected
