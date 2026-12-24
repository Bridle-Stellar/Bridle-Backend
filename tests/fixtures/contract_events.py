"""
XDR fixtures for the eight contract events that have no parser test yet
(issue #53), as ``([topic XDR...], value XDR)`` base64 pairs in the shape
Soroban RPC ``getEvents`` returns. The other four events
(``spend_approved``, ``spend_rejected``, ``kill_switch_toggled``,
``allowlist_entry_added``) already have real testnet fixtures in
``testnet_interface.py`` next to this file; together they cover all 12
events in Bridle-Contract's ``docs/INTERFACE.md``, "Events".

Provenance, per event:

- Shapes (topic order, data-map keys sorted by key, empty map rather than
  Void for field-less events) are taken from that INTERFACE.md table,
  which is generated from the contract spec embedded in the built wasm.
- ``ownership_transfer_proposed`` / ``ownership_transfer_cancelled`` carry
  the exact values INTERFACE.md records from the v0.2.0 testnet contract
  (ledgers 6074308 / 6074309: current owner GD4IDHGF..., pending owner
  GD57XJTA..., ``expires_at_ledger`` 6195268).
- The remaining six (``daily_cap_updated``, ``per_call_max_updated``,
  ``allowlist_entry_removed``, ``agent_added``, ``agent_removed``,
  ``ownership_transferred``) have not been emitted on testnet yet
  (INTERFACE.md says so), so there is no on-chain XDR to copy. Their
  fixtures were encoded with stellar-sdk's ``scval`` builders from the
  spec shapes above, reusing the real testnet deployment's addresses
  (owner / agent / merchant in ``testnet_interface.py``) and cap amounts
  in the same range as its policy (daily cap 10_000_000_000, per-call
  max 3_000_000_000). Address topic XDR below is byte-identical to the
  same addresses in the real fixtures, which pins the encoding.

No ledger or transaction hash is attached to these: they were not read
from a transaction, and CONTRIBUTING.md forbids committing one that
wasn't observed. Tests pass placeholder ledger/hash to
``decode_raw_event``.
"""

# daily_cap_updated: no further topics, data {new_cap: i128}
EVENT_DAILY_CAP_UPDATED = (
    [
        "AAAADwAAABFkYWlseV9jYXBfdXBkYXRlZAAAAA==",
    ],
    "AAAAEQAAAAEAAAABAAAADwAAAAduZXdfY2FwAAAAAAoAAAAAAAAAAAAAAASoF8gA",
)

# per_call_max_updated: no further topics, data {new_max: i128}
EVENT_PER_CALL_MAX_UPDATED = (
    [
        "AAAADwAAABRwZXJfY2FsbF9tYXhfdXBkYXRlZA==",
    ],
    "AAAAEQAAAAEAAAABAAAADwAAAAduZXdfbWF4AAAAAAoAAAAAAAAAAAAAAAEqBfIA",
)

# allowlist_entry_removed: topic destination (merchant), data {} (empty map)
EVENT_ALLOWLIST_ENTRY_REMOVED = (
    [
        "AAAADwAAABdhbGxvd2xpc3RfZW50cnlfcmVtb3ZlZAA=",
        "AAAAEgAAAAAAAAAA+/umYNb/ht7O83bwJUvL0DVX/3JV9whFPV2QOF60E9c=",
    ],
    "AAAAEQAAAAEAAAAA",
)

# agent_added: topic agent, data {} (empty map)
EVENT_AGENT_ADDED = (
    [
        "AAAADwAAAAthZ2VudF9hZGRlZAA=",
        "AAAAEgAAAAAAAAAAn18nvEABb+FYLranEqZB7kp2h+LiIO1TeQRrreIdjXU=",
    ],
    "AAAAEQAAAAEAAAAA",
)

# agent_removed: topic agent, data {} (empty map)
EVENT_AGENT_REMOVED = (
    [
        "AAAADwAAAA1hZ2VudF9yZW1vdmVkAAAA",
        "AAAAEgAAAAAAAAAAn18nvEABb+FYLranEqZB7kp2h+LiIO1TeQRrreIdjXU=",
    ],
    "AAAAEQAAAAEAAAAA",
)

# ownership_transfer_proposed: topic current_owner (owner),
# data {expires_at_ledger: u32, pending_owner: Address} (merchant)
EVENT_OWNERSHIP_TRANSFER_PROPOSED = (
    [
        "AAAADwAAABtvd25lcnNoaXBfdHJhbnNmZXJfcHJvcG9zZWQA",
        "AAAAEgAAAAAAAAAA+IGcxRwA6RRXXcCulG1HTHUseUkIL2fu6nqGP2boJp8=",
    ],
    "AAAAEQAAAAEAAAACAAAADwAAABFleHBpcmVzX2F0X2xlZGdlcgAAAAAAAAMAXohEAAAADwAAAA1wZW5kaW5nX293bmVyAAAAAAAAEgAAAAAAAAAA+/umYNb/ht7O83bwJUvL0DVX/3JV9whFPV2QOF60E9c=",
)

# ownership_transfer_cancelled: topic current_owner (owner),
# data {pending_owner: Address} (merchant)
EVENT_OWNERSHIP_TRANSFER_CANCELLED = (
    [
        "AAAADwAAABxvd25lcnNoaXBfdHJhbnNmZXJfY2FuY2VsbGVk",
        "AAAAEgAAAAAAAAAA+IGcxRwA6RRXXcCulG1HTHUseUkIL2fu6nqGP2boJp8=",
    ],
    "AAAAEQAAAAEAAAABAAAADwAAAA1wZW5kaW5nX293bmVyAAAAAAAAEgAAAAAAAAAA+/umYNb/ht7O83bwJUvL0DVX/3JV9whFPV2QOF60E9c=",
)

# ownership_transferred: topic previous_owner (owner),
# data {new_owner: Address} (merchant)
EVENT_OWNERSHIP_TRANSFERRED = (
    [
        "AAAADwAAABVvd25lcnNoaXBfdHJhbnNmZXJyZWQAAAA=",
        "AAAAEgAAAAAAAAAA+IGcxRwA6RRXXcCulG1HTHUseUkIL2fu6nqGP2boJp8=",
    ],
    "AAAAEQAAAAEAAAABAAAADwAAAAluZXdfb3duZXIAAAAAAAASAAAAAAAAAAD7+6Zg1v+G3s7zdvAlS8vQNVf/clX3CEU9XZA4XrQT1w==",
)
