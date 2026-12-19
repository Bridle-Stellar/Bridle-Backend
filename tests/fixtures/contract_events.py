"""
Checked-in base64 XDR fixtures for all 12 Bridle-Contract events defined in
`Bridle-Contract/docs/INTERFACE.md` ("Events", v0.2.0).

Fixture provenance
------------------
Every fixture is a 4-tuple ``(ledger, tx_hash, topic_xdr_list, value_xdr)``
matching the shape returned by Soroban RPC ``getEvents``:

1. **Verbatim testnet RPC captures** (from contract
   ``CAICNEKY4YT7M2K56RTI47WBFAUE2KZRKHZIYPFPQWGB23DDERZJVUK5``, re-exported
   from ``tests/fixtures/testnet_interface.py``):
   - ``EVENT_SPEND_APPROVED`` (ledger 5089637)
   - ``EVENT_SPEND_REJECTED`` (ledger 5089639, ``ExceedsPerCallMax``)
   - ``EVENT_KILL_SWITCH_TOGGLED`` (ledger 5089641, ``active=True``)
   - ``EVENT_ALLOWLIST_ENTRY_ADDED`` (ledger 5089635, ``category="compute"``)

2. **Encoded from Bridle-Contract v0.2.0 testnet JSON examples in
   ``docs/INTERFACE.md``** using ``stellar_sdk.scval`` (verified byte-for-byte
   against the verbatim captures above):
   - ``EVENT_OWNERSHIP_TRANSFER_PROPOSED`` (ledger 6074308, ``expires_at_ledger=6195268``)
   - ``EVENT_OWNERSHIP_TRANSFER_CANCELLED`` (ledger 6074309)

3. **Encoded from the ``docs/INTERFACE.md`` event table** (events not yet
   emitted on the initial testnet deployment run; ``ScMap`` keys sorted
   lexicographically and fieldless events encoded as an empty ``ScMap``, not
   ``SCV_VOID``, matching ``soroban-sdk`` 27):
   - ``EVENT_DAILY_CAP_UPDATED``
   - ``EVENT_PER_CALL_MAX_UPDATED``
   - ``EVENT_ALLOWLIST_ENTRY_REMOVED``
   - ``EVENT_AGENT_ADDED``
   - ``EVENT_AGENT_REMOVED``
   - ``EVENT_OWNERSHIP_TRANSFERRED``
"""

from __future__ import annotations

from tests.fixtures import testnet_interface as real

OWNER = real.OWNER
AGENT = real.AGENT
MERCHANT = real.MERCHANT
TOKEN = real.TOKEN

EventFixture = tuple[int, str, list[str], str]

# -- 1. Verbatim testnet captures ------------------------------------------------
EVENT_SPEND_APPROVED: EventFixture = real.EVENT_SPEND_APPROVED
EVENT_SPEND_REJECTED: EventFixture = real.EVENT_SPEND_REJECTED_PER_CALL
EVENT_KILL_SWITCH_TOGGLED: EventFixture = real.EVENT_KILL_SWITCH_ON
EVENT_ALLOWLIST_ENTRY_ADDED: EventFixture = real.EVENT_ALLOWLIST_ENTRY_ADDED

# -- 2. Bridle-Contract v0.2.0 INTERFACE.md testnet examples ---------------------
EVENT_OWNERSHIP_TRANSFER_PROPOSED: EventFixture = (
    6074308,
    "1111111111111111111111111111111111111111111111111111111111111106",
    [
        "AAAADwAAABtvd25lcnNoaXBfdHJhbnNmZXJfcHJvcG9zZWQA",
        "AAAAEgAAAAAAAAAA+IGcxRwA6RRXXcCulG1HTHUseUkIL2fu6nqGP2boJp8=",
    ],
    "AAAAEQAAAAEAAAACAAAADwAAABFleHBpcmVzX2F0X2xlZGdlcgAAAAAAAAMAXohEAAAADwAAAA1wZW5kaW5nX293bmVyAAAAAAAAEgAAAAAAAAAA+/umYNb/ht7O83bwJUvL0DVX/3JV9whFPV2QOF60E9c=",
)

EVENT_OWNERSHIP_TRANSFER_CANCELLED: EventFixture = (
    6074309,
    "1111111111111111111111111111111111111111111111111111111111111107",
    [
        "AAAADwAAABxvd25lcnNoaXBfdHJhbnNmZXJfY2FuY2VsbGVk",
        "AAAAEgAAAAAAAAAA+IGcxRwA6RRXXcCulG1HTHUseUkIL2fu6nqGP2boJp8=",
    ],
    "AAAAEQAAAAEAAAABAAAADwAAAA1wZW5kaW5nX293bmVyAAAAAAAAEgAAAAAAAAAA+/umYNb/ht7O83bwJUvL0DVX/3JV9whFPV2QOF60E9c=",
)

# -- 3. Spec-derived XDR fixtures from docs/INTERFACE.md -------------------------
EVENT_DAILY_CAP_UPDATED: EventFixture = (
    5089645,
    "1111111111111111111111111111111111111111111111111111111111111101",
    ["AAAADwAAABFkYWlseV9jYXBfdXBkYXRlZAAAAA=="],
    "AAAAEQAAAAEAAAABAAAADwAAAAduZXdfY2FwAAAAAAoAAAAAAAAAAAAAAASoF8gA",
)

EVENT_PER_CALL_MAX_UPDATED: EventFixture = (
    5089646,
    "1111111111111111111111111111111111111111111111111111111111111102",
    ["AAAADwAAABRwZXJfY2FsbF9tYXhfdXBkYXRlZA=="],
    "AAAAEQAAAAEAAAABAAAADwAAAAduZXdfbWF4AAAAAAoAAAAAAAAAAAAAAAEqBfIA",
)

EVENT_ALLOWLIST_ENTRY_REMOVED: EventFixture = (
    5089647,
    "1111111111111111111111111111111111111111111111111111111111111103",
    [
        "AAAADwAAABdhbGxvd2xpc3RfZW50cnlfcmVtb3ZlZAA=",
        "AAAAEgAAAAAAAAAA+/umYNb/ht7O83bwJUvL0DVX/3JV9whFPV2QOF60E9c=",
    ],
    "AAAAEQAAAAEAAAAA",
)

EVENT_AGENT_ADDED: EventFixture = (
    5089648,
    "1111111111111111111111111111111111111111111111111111111111111104",
    [
        "AAAADwAAAAthZ2VudF9hZGRlZAA=",
        "AAAAEgAAAAAAAAAAn18nvEABb+FYLranEqZB7kp2h+LiIO1TeQRrreIdjXU=",
    ],
    "AAAAEQAAAAEAAAAA",
)

EVENT_AGENT_REMOVED: EventFixture = (
    5089649,
    "1111111111111111111111111111111111111111111111111111111111111105",
    [
        "AAAADwAAAA1hZ2VudF9yZW1vdmVkAAAA",
        "AAAAEgAAAAAAAAAAn18nvEABb+FYLranEqZB7kp2h+LiIO1TeQRrreIdjXU=",
    ],
    "AAAAEQAAAAEAAAAA",
)

EVENT_OWNERSHIP_TRANSFERRED: EventFixture = (
    6074310,
    "1111111111111111111111111111111111111111111111111111111111111108",
    [
        "AAAADwAAABVvd25lcnNoaXBfdHJhbnNmZXJyZWQAAAA=",
        "AAAAEgAAAAAAAAAA+IGcxRwA6RRXXcCulG1HTHUseUkIL2fu6nqGP2boJp8=",
    ],
    "AAAAEQAAAAEAAAABAAAADwAAAAluZXdfb3duZXIAAAAAAAASAAAAAAAAAAD7+6Zg1v+G3s7zdvAlS8vQNVf/clX3CEU9XZA4XrQT1w==",
)

ALL_EVENT_FIXTURES: dict[str, EventFixture] = {
    "spend_approved": EVENT_SPEND_APPROVED,
    "spend_rejected": EVENT_SPEND_REJECTED,
    "daily_cap_updated": EVENT_DAILY_CAP_UPDATED,
    "per_call_max_updated": EVENT_PER_CALL_MAX_UPDATED,
    "kill_switch_toggled": EVENT_KILL_SWITCH_TOGGLED,
    "allowlist_entry_added": EVENT_ALLOWLIST_ENTRY_ADDED,
    "allowlist_entry_removed": EVENT_ALLOWLIST_ENTRY_REMOVED,
    "agent_added": EVENT_AGENT_ADDED,
    "agent_removed": EVENT_AGENT_REMOVED,
    "ownership_transfer_proposed": EVENT_OWNERSHIP_TRANSFER_PROPOSED,
    "ownership_transfer_cancelled": EVENT_OWNERSHIP_TRANSFER_CANCELLED,
    "ownership_transferred": EVENT_OWNERSHIP_TRANSFERRED,
}
