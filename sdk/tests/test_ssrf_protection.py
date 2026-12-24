"""
SSRF (Server-Side Request Forgery) protection tests for fetch_paid_url.

Tests the _ssrf module directly and integration with BridleClient.fetch()
to ensure private, loopback, link-local, and metadata IPs are blocked after
DNS resolution, including across redirects.
"""

import base64
import json
import os
from unittest.mock import patch

import httpx
import pytest
from sdk_helpers import TEST_NETWORK_PASSPHRASE, TEST_VALID_UNTIL_LEDGER, build_payment_transaction, build_unsigned_entry
from stellar_sdk import Keypair, scval
from stellar_sdk.strkey import StrKey

import bridle_sdk.client as client_module
from bridle_sdk import BridleClient, X402Error
from bridle_sdk._ssrf import SSRFBlockedError, validate_url_not_ssrf

AGENT = Keypair.random()
PAY_TO = Keypair.random().public_key
ASSET = StrKey.encode_contract(b"\x07" * 32)
CONTRACT_ID = StrKey.encode_contract(b"\x01" * 32)
AMOUNT = 10_000
RELAY = "http://relay.test"
API_KEY = "brdl_test"

REQUIREMENT = {
    "scheme": "exact",
    "network": "stellar:testnet",
    "amount": str(AMOUNT),
    "asset": ASSET,
    "payTo": PAY_TO,
    "maxTimeoutSeconds": 60,
    "extra": {"areFeesSponsored": True},
}


def _b64(obj) -> str:
    return base64.b64encode(json.dumps(obj).encode()).decode()


def _required(**overrides) -> dict:
    body = {"x402Version": 2, "resource": {"url": "https://paid.example", "description": "data"}, "accepts": [REQUIREMENT]}
    body.update(overrides)
    return body


def _prepared() -> dict:
    spend = build_unsigned_entry(
        CONTRACT_ID,
        "check_and_record_spend",
        [scval.to_address(AGENT.public_key), scval.to_address(PAY_TO), scval.to_address(ASSET), scval.to_int128(AMOUNT)],
        authorizer=AGENT.public_key,
    )
    tx_xdr, entry_xdr = build_payment_transaction(ASSET, AGENT.public_key, PAY_TO, AMOUNT)
    return {
        "network_passphrase": TEST_NETWORK_PASSPHRASE,
        "spend_auth_entry_xdr": spend,
        "spend_valid_until_ledger": TEST_VALID_UNTIL_LEDGER,
        "payment_transaction_xdr": tx_xdr,
        "payment_auth_entry_xdr": entry_xdr,
        "payment_valid_until_ledger": TEST_VALID_UNTIL_LEDGER,
    }


def _client(**kwargs) -> BridleClient:
    defaults = dict(api_key=API_KEY, contract_id=CONTRACT_ID, network_passphrase=TEST_NETWORK_PASSPHRASE)
    defaults.update(kwargs)
    return BridleClient(relay_url=RELAY, agent_secret_key=AGENT.secret, **defaults)


# -- Direct _ssrf module tests ------------------------------------------------------------------


def test_ipv4_loopback_blocked():
    """127.0.0.1 is blocked."""
    with pytest.raises(SSRFBlockedError, match="blocked IP"):
        validate_url_not_ssrf("127.0.0.1")


def test_ipv4_private_10_blocked():
    """10.0.0.0/8 (Class A private) is blocked."""
    with pytest.raises(SSRFBlockedError, match="blocked IP"):
        validate_url_not_ssrf("10.0.0.1")


def test_ipv4_private_172_blocked():
    """172.16.0.0/12 (Class B private) is blocked."""
    with pytest.raises(SSRFBlockedError, match="blocked IP"):
        validate_url_not_ssrf("172.16.0.1")
    with pytest.raises(SSRFBlockedError):
        validate_url_not_ssrf("172.31.255.255")


def test_ipv4_private_192_blocked():
    """192.168.0.0/16 (Class C private) is blocked."""
    with pytest.raises(SSRFBlockedError, match="blocked IP"):
        validate_url_not_ssrf("192.168.1.1")


def test_ipv4_aws_metadata_endpoint_blocked():
    """169.254.169.254 (AWS metadata endpoint) is blocked."""
    with pytest.raises(SSRFBlockedError, match="blocked IP"):
        validate_url_not_ssrf("169.254.169.254")


def test_ipv4_link_local_blocked():
    """169.254.0.0/16 (link-local, except metadata) is blocked."""
    with pytest.raises(SSRFBlockedError, match="blocked IP"):
        validate_url_not_ssrf("169.254.1.1")


def test_ipv4_public_allowed():
    """Public IPv4 addresses are allowed."""
    validate_url_not_ssrf("8.8.8.8")  # Google DNS
    validate_url_not_ssrf("1.1.1.1")  # Cloudflare DNS


def test_ipv6_loopback_blocked():
    """::1 (IPv6 loopback) is blocked."""
    with pytest.raises(SSRFBlockedError, match="blocked IP"):
        validate_url_not_ssrf("::1")


def test_ipv6_link_local_blocked():
    """fe80::/10 (IPv6 link-local) is blocked."""
    with pytest.raises(SSRFBlockedError, match="blocked IP"):
        validate_url_not_ssrf("fe80::1")


def test_ipv6_unique_local_blocked():
    """fc00::/7 (IPv6 Unique Local Addresses) is blocked."""
    with pytest.raises(SSRFBlockedError, match="blocked IP"):
        validate_url_not_ssrf("fc00::1")
    with pytest.raises(SSRFBlockedError):
        validate_url_not_ssrf("fd00::1")


def test_ipv6_public_allowed():
    """Public IPv6 addresses are allowed."""
    validate_url_not_ssrf("2001:4860:4860::8888")  # Google Public DNS


def test_hostname_resolved_to_loopback_blocked():
    """Hostnames that resolve to loopback are blocked."""
    with pytest.raises(SSRFBlockedError):
        validate_url_not_ssrf("localhost")


def test_allow_private_for_testing_env_var():
    """BRIDLE_ALLOW_PRIVATE_IPS=1 bypasses SSRF checks (for tests)."""
    with patch.dict(os.environ, {"BRIDLE_ALLOW_PRIVATE_IPS": "1"}):
        # These should not raise
        validate_url_not_ssrf("127.0.0.1")
        validate_url_not_ssrf("localhost")
        validate_url_not_ssrf("10.0.0.1")


# -- Integration tests: BridleClient.fetch() ---------------------------------------------------


def _mock_world_for_ssrf_test(monkeypatch, url_to_deny: str | None = None):
    """Install a mock that tracks requests and can deny specific URLs."""

    class SSRFTestWorld:
        def __init__(self):
            self.requests: list[httpx.Request] = []
            self.url_to_deny = url_to_deny
            self.approved = {
                "status": "approved",
                "transaction_id": "bridle-tx-1",
                "contract_tx_hash": "ab" * 32,
                "spent_today": 10000.0,
                "remaining_today": 90000.0,
            }

        def handle(self, request: httpx.Request) -> httpx.Response:
            self.requests.append(request)
            if request.url.host == "relay.test":
                if request.url.path.endswith("/prepare"):
                    return httpx.Response(200, json=_prepared())
                return httpx.Response(200, json=self.approved)
            return httpx.Response(200, json={"data": 42}, headers={"PAYMENT-RESPONSE": _b64({})})

    holder: dict = {}

    def install(**kwargs) -> SSRFTestWorld:
        w = SSRFTestWorld(**kwargs)
        holder["w"] = w
        real_sync, real_async = httpx.Client, httpx.AsyncClient
        monkeypatch.setattr(client_module.httpx, "Client", lambda **kw: real_sync(transport=httpx.MockTransport(w.handle), **kw))
        monkeypatch.setattr(client_module.httpx, "AsyncClient", lambda **kw: real_async(transport=httpx.MockTransport(w.handle), **kw))
        return w

    return install


@pytest.fixture
def ssrf_world(monkeypatch):
    return _mock_world_for_ssrf_test(monkeypatch)


def test_public_url_allowed_through_fetch(ssrf_world):
    """A public URL is allowed and fetch() completes normally."""
    ssrf_world()
    result = _client().fetch("https://8.8.8.8/api")
    assert result.response.status_code == 200


def test_loopback_url_blocked_before_first_request(ssrf_world, monkeypatch):
    """127.0.0.1 is blocked before even making the HTTP request."""
    world = ssrf_world()
    with pytest.raises(X402Error, match="blocked IP"):
        _client().fetch("http://127.0.0.1/api")
    # No request to the backend should have been made
    assert len(world.requests) == 0


def test_private_ip_10_blocked(ssrf_world):
    """10.x.x.x is blocked."""
    ssrf_world()
    with pytest.raises(X402Error, match="blocked IP"):
        _client().fetch("http://10.0.0.1/api")


def test_private_ip_192_blocked(ssrf_world):
    """192.168.x.x is blocked."""
    ssrf_world()
    with pytest.raises(X402Error, match="blocked IP"):
        _client().fetch("http://192.168.1.1/api")


def test_localhost_blocked(ssrf_world):
    """localhost hostname is blocked (resolves to 127.0.0.1)."""
    ssrf_world()
    with pytest.raises(X402Error, match="blocked IP"):
        _client().fetch("http://localhost/api")


def test_aws_metadata_endpoint_blocked(ssrf_world):
    """169.254.169.254 (AWS EC2 metadata) is blocked."""
    ssrf_world()
    with pytest.raises(X402Error, match="blocked IP"):
        _client().fetch("http://169.254.169.254/api")


async def test_ssrf_check_on_async_fetch():
    """Async fetch_async() also validates SSRF."""
    # Using a direct call without HTTP mocking to test the IP validation
    client = _client()
    with pytest.raises(X402Error, match="blocked IP"):
        await client.fetch_async("http://127.0.0.1/api")


def test_ipv6_loopback_via_bracket_syntax_blocked(ssrf_world):
    """::1 (IPv6 loopback with bracket syntax) is blocked."""
    ssrf_world()
    with pytest.raises(X402Error, match="blocked IP"):
        _client().fetch("http://[::1]/api")


def test_ssrf_check_bypassed_with_env_var(ssrf_world, monkeypatch):
    """BRIDLE_ALLOW_PRIVATE_IPS=1 allows private IPs (for testing environments)."""
    with monkeypatch.context() as mp:
        mp.setenv("BRIDLE_ALLOW_PRIVATE_IPS", "1")
        ssrf_world()
        # This should now succeed (or fail for other reasons, not SSRF)
        result = _client().fetch("http://127.0.0.1/api")
        assert result.response.status_code == 200


def test_port_in_url_does_not_bypass_ssrf(ssrf_world):
    """URLs with explicit ports are still validated."""
    ssrf_world()
    with pytest.raises(X402Error, match="blocked IP"):
        _client().fetch("http://192.168.1.1:8080/api")


def test_url_with_credentials_still_validated(ssrf_world):
    """URLs with embedded credentials are still validated."""
    ssrf_world()
    with pytest.raises(X402Error, match="blocked IP"):
        _client().fetch("http://user:pass@10.0.0.1/api")


def test_malformed_url_raises_x402_error(ssrf_world):
    """A URL that cannot be parsed raises X402Error (not SSRFBlockedError)."""
    ssrf_world()
    with pytest.raises(X402Error, match="Could not parse hostname"):
        _client().fetch("http:///nohost")
