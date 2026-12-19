"""
The ScVal decoders in app/services/soroban_client.py, run against real
values read back from Bridle-Contract's testnet deployment
(tests/fixtures/testnet_interface.py), plus the malformed shapes they must
refuse rather than paper over with defaults.
"""

import json
import logging
from types import SimpleNamespace

import pytest
from stellar_sdk import Address, scval
from stellar_sdk import xdr as stellar_xdr

from app.config import Settings
from app.services.soroban_client import (
    CONTRACT_REJECT_REASONS,
    SorobanCallError,
    SorobanContractClient,
    _parse_policy_snapshot,
    _parse_spend_outcome,
    _parse_spend_status,
    decode_event_or_skip,
    decode_raw_event,
    parse_spend_outcome_value,
)
from tests.fixtures import testnet_interface as real


def _scval(b64: str) -> stellar_xdr.SCVal:
    return stellar_xdr.SCVal.from_xdr(b64)


def _map(**fields) -> stellar_xdr.SCVal:
    # soroban-sdk sorts struct map keys; do the same so these look like real contract output.
    return scval.to_map({scval.to_symbol(k): v for k, v in sorted(fields.items())})


def _valid_policy_fields(**overrides) -> dict:
    fields = dict(
        agents=scval.to_vec([scval.to_address(real.AGENT)]),
        allowlist=scval.to_vec([_map(category=scval.to_symbol("compute"), destination=scval.to_address(real.MERCHANT))]),
        daily_cap=scval.to_int128(10_000_000_000),
        kill_switch=scval.to_bool(False),
        owner=scval.to_address(real.OWNER),
        per_call_max=scval.to_int128(3_000_000_000),
        token=scval.to_address(real.TOKEN),
    )
    fields.update(overrides)
    return fields


# -- get_policy -------------------------------------------------------------------


def test_policy_snapshot_from_testnet():
    snapshot = _parse_policy_snapshot(_scval(real.GET_POLICY_RESULT))

    assert snapshot.owner == real.OWNER
    assert snapshot.agents == [real.AGENT]
    assert snapshot.token == real.TOKEN
    assert snapshot.daily_cap == 10_000_000_000
    assert snapshot.per_call_max == 3_000_000_000
    assert snapshot.kill_switch_active is False
    assert len(snapshot.allowlist) == 1
    assert snapshot.allowlist[0].destination == real.MERCHANT
    assert snapshot.allowlist[0].category == "compute"


def test_policy_snapshot_reads_kill_switch_on():
    snapshot = _parse_policy_snapshot(_map(**_valid_policy_fields(kill_switch=scval.to_bool(True))))
    assert snapshot.kill_switch_active is True


def test_policy_snapshot_missing_kill_switch_raises_instead_of_defaulting_off():
    fields = _valid_policy_fields()
    del fields["kill_switch"]
    with pytest.raises(SorobanCallError, match="kill_switch"):
        _parse_policy_snapshot(_map(**fields))


def test_policy_snapshot_rejects_old_guessed_field_name():
    # The pre-verification parser read `kill_switch_active`; the contract calls it `kill_switch`.
    fields = _valid_policy_fields()
    fields["kill_switch_active"] = fields.pop("kill_switch")
    with pytest.raises(SorobanCallError):
        _parse_policy_snapshot(_map(**fields))


def test_policy_snapshot_wrong_type_raises():
    with pytest.raises(SorobanCallError, match="daily_cap"):
        _parse_policy_snapshot(_map(**_valid_policy_fields(daily_cap=scval.to_bool(True))))


def test_policy_snapshot_non_map_raises():
    with pytest.raises(SorobanCallError):
        _parse_policy_snapshot(scval.to_void())


# -- get_spend_status ------------------------------------------------------------------


def test_spend_status_from_testnet():
    status = _parse_spend_status(_scval(real.GET_SPEND_STATUS_RESULT))

    assert status.daily_cap == 10_000_000_000
    assert status.period_start == 1791417600
    assert status.spent_today == 500_000_000
    assert status.remaining_today == 9_500_000_000


def test_spend_status_negative_remaining_is_kept_signed():
    status = _parse_spend_status(
        _map(
            daily_cap=scval.to_int128(100),
            period_start=scval.to_uint64(1791417600),
            remaining_today=scval.to_int128(-50),
            spent_today=scval.to_int128(150),
        )
    )
    assert status.remaining_today == -50


def test_spend_status_missing_field_raises():
    with pytest.raises(SorobanCallError, match="spent_today"):
        _parse_spend_status(_map(daily_cap=scval.to_int128(1), period_start=scval.to_uint64(1), remaining_today=scval.to_int128(1)))


# -- check_and_record_spend → SpendOutcome -----------------------------------------------


def test_spend_outcome_approved_from_testnet_meta_v4():
    outcome = _parse_spend_outcome(real.META_SPEND_APPROVED)

    assert outcome.approved is True
    assert outcome.spent_today == 500_000_000
    assert outcome.remaining_today == 9_500_000_000


def test_spend_outcome_rejected_from_testnet_meta_v4():
    outcome = _parse_spend_outcome(real.META_SPEND_REJECTED)

    assert outcome.approved is False
    assert outcome.reason == "ExceedsPerCallMax"


@pytest.mark.parametrize("variant", CONTRACT_REJECT_REASONS)
def test_spend_outcome_every_reject_reason(variant):
    value = scval.to_vec([scval.to_symbol("Rejected"), scval.to_vec([scval.to_symbol(variant)])])
    assert parse_spend_outcome_value(value).reason == variant


@pytest.mark.parametrize(
    "value",
    [
        scval.to_vec([scval.to_symbol("Approved")]),
        scval.to_vec([scval.to_symbol("Rejected"), scval.to_symbol("ExceedsPerCallMax")]),  # bare symbol, not the enum vec
        scval.to_vec([scval.to_symbol("Rejected"), scval.to_vec([scval.to_symbol("SomethingNew")])]),
        scval.to_vec([scval.to_symbol("Pending"), scval.to_void()]),
        scval.to_map({scval.to_symbol("Approved"): scval.to_void()}),
    ],
)
def test_spend_outcome_unrecognized_shapes_raise(value):
    with pytest.raises(SorobanCallError):
        parse_spend_outcome_value(value)


def test_spend_outcome_without_meta_raises():
    with pytest.raises(SorobanCallError):
        _parse_spend_outcome(None)


# -- events ------------------------------------------------------------------------------


def test_spend_approved_event_from_testnet():
    event = decode_raw_event(*real.EVENT_SPEND_APPROVED)

    assert event.event_type == "spend_approved"
    assert event.topic == f"spend_approved.{real.AGENT}.{real.MERCHANT}"
    assert event.data == {"amount": 500_000_000, "remaining_today": 9_500_000_000, "spent_today": 500_000_000, "token": real.TOKEN}


def test_spend_rejected_event_from_testnet():
    event = decode_raw_event(*real.EVENT_SPEND_REJECTED_PER_CALL)

    assert event.event_type == "spend_rejected"
    assert event.data == {"amount": 4_000_000_000, "reason": ["ExceedsPerCallMax"], "token": real.TOKEN}


def test_policy_events_from_testnet():
    added = decode_raw_event(*real.EVENT_ALLOWLIST_ENTRY_ADDED)
    assert added.topic == f"allowlist_entry_added.{real.MERCHANT}"
    assert added.data == {"category": "compute"}

    toggled = decode_raw_event(*real.EVENT_KILL_SWITCH_ON)
    assert toggled.topic == "kill_switch_toggled"
    assert toggled.data == {"active": True}


def test_event_data_holds_no_address_objects():
    # json.dumps in the sync worker would raise on a stellar_sdk Address.
    for raw in (real.EVENT_SPEND_APPROVED, real.EVENT_SPEND_REJECTED_PER_CALL, real.EVENT_ALLOWLIST_ENTRY_ADDED):
        event = decode_raw_event(*raw)
        json.dumps(event.data)
        assert "Address" not in event.topic
        assert not any(isinstance(v, Address) for v in event.data.values())


# -- forward compatibility: extra fields, extra topics, unknown events -------------------


def _xdr(val: stellar_xdr.SCVal) -> str:
    return val.to_xdr()


def test_known_event_with_extra_topics_and_extra_data_fields_is_parsed():
    topics = [
        _xdr(scval.to_symbol("spend_approved")),
        _xdr(scval.to_address(real.AGENT)),
        _xdr(scval.to_address(real.MERCHANT)),
        _xdr(scval.to_symbol("compute")),  # extra trailing topic from a newer contract
        _xdr(scval.to_uint32(2)),  # extra schema version topic
    ]
    value = _xdr(
        _map(
            amount=scval.to_int128(500_000_000),
            memo_hash=scval.to_bytes(b"\xde\xad\xbe\xef"),
            metadata=_map(region=scval.to_symbol("us_east"), sponsor=scval.to_address(real.OWNER)),
            remaining_today=scval.to_int128(9_500_000_000),
            schema_version=scval.to_uint32(2),
            spent_today=scval.to_int128(500_000_000),
            token=scval.to_address(real.TOKEN),
        )
    )

    event = decode_event_or_skip(5089700, "tx-extra-fields", topics, value)

    assert event is not None
    assert event.event_type == "spend_approved"
    assert event.topic == f"spend_approved.{real.AGENT}.{real.MERCHANT}.compute.2"
    assert event.data["amount"] == 500_000_000
    assert event.data["token"] == real.TOKEN
    assert event.data["schema_version"] == 2
    assert event.data["memo_hash"] == "deadbeef"
    assert event.data["metadata"] == {"region": "us_east", "sponsor": real.OWNER}
    # Must remain JSON-serializable for ContractEvent.data storage.
    json.dumps(event.data)


def test_unknown_event_is_skipped_with_warning_and_no_exception(caplog):
    topics = [
        _xdr(scval.to_symbol("future_budget_alert")),
        _xdr(scval.to_address(real.AGENT)),
        _xdr(scval.to_symbol("threshold_80pct")),
    ]
    # Even a non-map value on an unknown event must not crash the decoder.
    value = _xdr(scval.to_void())

    with caplog.at_level(logging.WARNING, logger="bridle.soroban_client"):
        event = decode_event_or_skip(5089701, "tx-unknown-evt", topics, value)

    assert event is None
    assert any("future_budget_alert" in rec.getMessage() and "5089701" in rec.getMessage() for rec in caplog.records)


def test_empty_or_corrupt_event_is_skipped_with_warning_and_no_exception(caplog):
    with caplog.at_level(logging.WARNING, logger="bridle.soroban_client"):
        empty_topic = decode_event_or_skip(5089702, "tx-empty-topic", [], _xdr(_map()))
        bad_topic = decode_event_or_skip(5089703, "tx-bad-topic", ["not-valid-xdr!!!"], _xdr(_map()))
        bad_known_value = decode_event_or_skip(
            5089704,
            "tx-bad-known-val",
            [_xdr(scval.to_symbol("kill_switch_toggled"))],
            _xdr(scval.to_void()),
        )

    assert empty_topic is None
    assert bad_topic is None
    assert bad_known_value is None
    assert len(caplog.records) >= 3


async def test_fetch_new_events_skips_unknown_events_and_keeps_known_ones(caplog):
    extra_known_topics = [
        _xdr(scval.to_symbol("allowlist_entry_added")),
        _xdr(scval.to_address(real.MERCHANT)),
        _xdr(scval.to_symbol("v2_tag")),
    ]
    extra_known_value = _xdr(_map(category=scval.to_symbol("compute"), added_by=scval.to_address(real.OWNER)))

    rpc_events = [
        SimpleNamespace(
            ledger=real.EVENT_SPEND_APPROVED[0],
            transaction_hash=real.EVENT_SPEND_APPROVED[1],
            topic=real.EVENT_SPEND_APPROVED[2],
            value=real.EVENT_SPEND_APPROVED[3],
        ),
        SimpleNamespace(
            ledger=5089638,
            transaction_hash="tx-unknown-future",
            topic=[_xdr(scval.to_symbol("policy_migrated")), _xdr(scval.to_uint32(3))],
            value=_xdr(_map(version=scval.to_uint32(3))),
        ),
        SimpleNamespace(
            ledger=5089639,
            transaction_hash="tx-unknown-void",
            topic=[_xdr(scval.to_symbol("heartbeat"))],
            value=_xdr(scval.to_void()),
        ),
        SimpleNamespace(
            ledger=5089640,
            transaction_hash="tx-known-extra",
            topic=extra_known_topics,
            value=extra_known_value,
        ),
    ]

    class _FakeServer:
        async def get_events(self, **_kwargs):
            return SimpleNamespace(events=rpc_events)

        async def close(self) -> None:
            pass

    client = SorobanContractClient(Settings(bridle_contract_id=real.CONTRACT_ID))
    client._server = _FakeServer()  # type: ignore[assignment]

    with caplog.at_level(logging.WARNING, logger="bridle.soroban_client"):
        parsed = await client.fetch_new_events(start_ledger=5089635)

    assert [e.event_type for e in parsed] == ["spend_approved", "allowlist_entry_added"]
    assert parsed[0].data["amount"] == 500_000_000
    assert parsed[1].data == {"added_by": real.OWNER, "category": "compute"}
    assert any("policy_migrated" in rec.getMessage() for rec in caplog.records)
    assert any("heartbeat" in rec.getMessage() for rec in caplog.records)


def test_struct_decoders_tolerate_extra_fields_from_newer_contract():
    # PolicySnapshot + AllowlistEntry with extra future fields
    policy_fields = _valid_policy_fields(
        allowlist=scval.to_vec(
            [
                _map(
                    category=scval.to_symbol("compute"),
                    destination=scval.to_address(real.MERCHANT),
                    label=scval.to_string("GPU provider"),
                )
            ]
        ),
        contract_version=scval.to_uint32(2),
        paused_until=scval.to_uint64(0),
    )
    snapshot = _parse_policy_snapshot(_map(**policy_fields))
    assert snapshot.owner == real.OWNER
    assert snapshot.allowlist[0].destination == real.MERCHANT

    # SpendStatus with extra future fields
    status = _parse_spend_status(
        _map(
            daily_cap=scval.to_int128(1000),
            period_start=scval.to_uint64(1791417600),
            remaining_today=scval.to_int128(600),
            spent_today=scval.to_int128(400),
            tx_count_today=scval.to_uint32(3),
        )
    )
    assert status.spent_today == 400
    assert status.remaining_today == 600

    # SpendOutcome::Approved receipt with extra future fields
    receipt = _map(
        remaining_today=scval.to_int128(600),
        spent_today=scval.to_int128(400),
        window_id=scval.to_uint64(42),
    )
    outcome = parse_spend_outcome_value(scval.to_vec([scval.to_symbol("Approved"), receipt]))
    assert outcome.approved is True
    assert outcome.spent_today == 400
    assert outcome.remaining_today == 600
