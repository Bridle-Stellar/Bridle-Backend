"""
The ScVal decoders in app/services/soroban_client.py, run against real
values read back from Bridle-Contract's testnet deployment
(tests/fixtures/testnet_interface.py), plus the malformed shapes they must
refuse rather than paper over with defaults.
"""

import pytest
from stellar_sdk import Address, scval
from stellar_sdk import xdr as stellar_xdr

from app.services.soroban_client import (
    ALL_CONTRACT_EVENTS,
    CONTRACT_REJECT_REASONS,
    SorobanCallError,
    _parse_policy_snapshot,
    _parse_spend_outcome,
    _parse_spend_status,
    decode_raw_event,
    parse_spend_outcome_value,
)
from tests.fixtures import contract_events as all_events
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
    import json

    for name, raw in all_events.ALL_EVENT_FIXTURES.items():
        event = decode_raw_event(*raw)
        assert event.event_type == name
        json.dumps(event.data)
        assert "Address" not in event.topic
        assert not any(isinstance(v, Address) for v in event.data.values())


def test_all_12_contract_events_have_fixtures():
    assert len(ALL_CONTRACT_EVENTS) == 12
    assert set(all_events.ALL_EVENT_FIXTURES.keys()) == set(ALL_CONTRACT_EVENTS)


@pytest.mark.parametrize(
    ("fixture", "expected_type", "expected_topic", "expected_data"),
    [
        (
            all_events.EVENT_SPEND_APPROVED,
            "spend_approved",
            f"spend_approved.{real.AGENT}.{real.MERCHANT}",
            {
                "amount": 500_000_000,
                "remaining_today": 9_500_000_000,
                "spent_today": 500_000_000,
                "token": real.TOKEN,
            },
        ),
        (
            all_events.EVENT_SPEND_REJECTED,
            "spend_rejected",
            f"spend_rejected.{real.AGENT}.{real.MERCHANT}",
            {
                "amount": 4_000_000_000,
                "reason": ["ExceedsPerCallMax"],
                "token": real.TOKEN,
            },
        ),
        (
            all_events.EVENT_DAILY_CAP_UPDATED,
            "daily_cap_updated",
            "daily_cap_updated",
            {"new_cap": 20_000_000_000},
        ),
        (
            all_events.EVENT_PER_CALL_MAX_UPDATED,
            "per_call_max_updated",
            "per_call_max_updated",
            {"new_max": 5_000_000_000},
        ),
        (
            all_events.EVENT_KILL_SWITCH_TOGGLED,
            "kill_switch_toggled",
            "kill_switch_toggled",
            {"active": True},
        ),
        (
            all_events.EVENT_ALLOWLIST_ENTRY_ADDED,
            "allowlist_entry_added",
            f"allowlist_entry_added.{real.MERCHANT}",
            {"category": "compute"},
        ),
        (
            all_events.EVENT_ALLOWLIST_ENTRY_REMOVED,
            "allowlist_entry_removed",
            f"allowlist_entry_removed.{real.MERCHANT}",
            {},
        ),
        (
            all_events.EVENT_AGENT_ADDED,
            "agent_added",
            f"agent_added.{real.AGENT}",
            {},
        ),
        (
            all_events.EVENT_AGENT_REMOVED,
            "agent_removed",
            f"agent_removed.{real.AGENT}",
            {},
        ),
        (
            all_events.EVENT_OWNERSHIP_TRANSFER_PROPOSED,
            "ownership_transfer_proposed",
            f"ownership_transfer_proposed.{real.OWNER}",
            {
                "expires_at_ledger": 6_195_268,
                "pending_owner": real.MERCHANT,
            },
        ),
        (
            all_events.EVENT_OWNERSHIP_TRANSFER_CANCELLED,
            "ownership_transfer_cancelled",
            f"ownership_transfer_cancelled.{real.OWNER}",
            {"pending_owner": real.MERCHANT},
        ),
        (
            all_events.EVENT_OWNERSHIP_TRANSFERRED,
            "ownership_transferred",
            f"ownership_transferred.{real.OWNER}",
            {"new_owner": real.MERCHANT},
        ),
    ],
    ids=list(ALL_CONTRACT_EVENTS),
)
def test_decode_all_12_contract_events(fixture, expected_type, expected_topic, expected_data):
    ledger, tx_hash, topics, value = fixture
    event = decode_raw_event(ledger, tx_hash, topics, value)

    assert event.ledger == ledger
    assert event.tx_hash == tx_hash
    assert event.event_type == expected_type
    assert event.topic == expected_topic
    assert event.data == expected_data


def test_event_data_void_raises_instead_of_empty_map():
    # Per INTERFACE.md, fieldless events carry an empty ScMap, never SCV_VOID.
    ledger, tx_hash, topics, _ = all_events.EVENT_AGENT_ADDED
    with pytest.raises(SorobanCallError, match="event data map"):
        decode_raw_event(ledger, tx_hash, topics, scval.to_void().to_xdr())


def test_scval_encoding_matches_verbatim_testnet_capture():
    # Confirms the scval encoder used for spec-derived fixtures produces
    # byte-identical XDR to the live Soroban host on testnet.
    rebuilt_topics = [
        scval.to_symbol("spend_approved").to_xdr(),
        scval.to_address(real.AGENT).to_xdr(),
        scval.to_address(real.MERCHANT).to_xdr(),
    ]
    rebuilt_value = _map(
        amount=scval.to_int128(500_000_000),
        remaining_today=scval.to_int128(9_500_000_000),
        spent_today=scval.to_int128(500_000_000),
        token=scval.to_address(real.TOKEN),
    ).to_xdr()

    assert rebuilt_topics == real.EVENT_SPEND_APPROVED[2]
    assert rebuilt_value == real.EVENT_SPEND_APPROVED[3]
