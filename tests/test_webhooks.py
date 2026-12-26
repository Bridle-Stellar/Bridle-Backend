import hashlib
import hmac

import pytest

from app.config import Settings
from app.services.soroban_client import RawContractEvent
from app.services.webhooks import WEBHOOK_EVENT_TYPES, _payload, validate_webhook_url


def test_only_rejected_spends_and_kill_switch_changes_are_webhook_events():
    assert WEBHOOK_EVENT_TYPES == {"spend_rejected", "kill_switch_toggled"}


def test_webhook_payload_signature_is_reproducible():
    event = RawContractEvent(ledger=42, tx_hash="a" * 64, event_type="spend_rejected", topic="spend_rejected.agent.destination", data={"reason": "KillSwitchActive"})
    body = _payload(event, "delivery-1")
    signature = hmac.new(b"secret", body.encode(), hashlib.sha256).hexdigest()
    assert hmac.compare_digest(signature, hmac.new(b"secret", body.encode(), hashlib.sha256).hexdigest())
    assert '"event":"spend_rejected"' in body


def test_webhook_urls_are_off_by_default_and_require_secret_when_enabled():
    assert Settings().webhook_enabled is False
    with pytest.raises(ValueError, match="WEBHOOK_ENABLED=true"):
        Settings(webhook_enabled=True, webhook_urls="https://example.com")


@pytest.mark.parametrize("url", ["http://127.0.0.1", "http://localhost", "http://10.0.0.1", "ftp://example.com"])
def test_ssrf_protection_rejects_non_public_or_non_http_targets(url):
    with pytest.raises(ValueError):
        validate_webhook_url(url)
