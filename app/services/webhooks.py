"""Signed, SSRF-safe outbound notifications for important contract events."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import ipaddress
import json
import socket
from datetime import datetime, timezone
from urllib.parse import urlsplit

import httpx
from sqlalchemy import select

from app.config import Settings
from app.database import session_scope
from app.models import WebhookDelivery
from app.services.soroban_client import RawContractEvent

WEBHOOK_EVENT_TYPES = frozenset({"spend_rejected", "kill_switch_toggled"})


def validate_webhook_url(url: str) -> None:
    """Reject URLs that could target local, private, or link-local services."""
    parsed = urlsplit(url)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username or parsed.password:
        raise ValueError("Webhook URL must be an HTTP(S) URL without credentials.")
    if parsed.port not in {None, 80, 443}:
        raise ValueError("Webhook URL must use the default HTTP or HTTPS port.")
    try:
        addresses = {item[4][0] for item in socket.getaddrinfo(parsed.hostname, parsed.port or (443 if parsed.scheme == "https" else 80), type=socket.SOCK_STREAM)}
    except socket.gaierror as exc:
        raise ValueError("Webhook hostname could not be resolved.") from exc
    for address in addresses:
        ip = ipaddress.ip_address(address)
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast or ip.is_unspecified:
            raise ValueError("Webhook URL resolves to a non-public address.")


def _payload(event: RawContractEvent, delivery_id: str) -> str:
    return json.dumps({"id": delivery_id, "event": event.event_type, "occurred_at": datetime.now(timezone.utc).isoformat(), "ledger": event.ledger, "transaction_hash": event.tx_hash, "topic": event.topic, "data": event.data}, sort_keys=True, separators=(",", ":"))


class WebhookDispatcher:
    def __init__(self, settings: Settings):
        self.settings = settings

    async def dispatch(self, event: RawContractEvent) -> None:
        if not self.settings.webhook_enabled or event.event_type not in WEBHOOK_EVENT_TYPES:
            return
        for url in self.settings.webhook_urls_list:
            try:
                validate_webhook_url(url)
            except ValueError:
                async with session_scope() as db:
                    existing = await db.scalar(select(WebhookDelivery).where(WebhookDelivery.event_id == event.tx_hash, WebhookDelivery.webhook_url == url))
                    if existing is None:
                        db.add(WebhookDelivery(event_id=event.tx_hash, event_type=event.event_type, webhook_url=url, payload="{}", status="failed", attempts=0, last_error="Rejected by SSRF protection"))
                        await db.commit()
                continue
            async with session_scope() as db:
                existing = await db.scalar(select(WebhookDelivery).where(WebhookDelivery.event_id == event.tx_hash, WebhookDelivery.webhook_url == url))
                if existing is not None:
                    continue
                delivery = WebhookDelivery(event_id=event.tx_hash, event_type=event.event_type, webhook_url=url, payload="", status="pending")
                db.add(delivery)
                await db.commit()
                await db.refresh(delivery)
                body = _payload(event, delivery.id)
                delivery.payload = body
                await db.commit()
                delivery_id = delivery.id
            await self._deliver(delivery_id, url, event.event_type, body)

    async def _deliver(self, delivery_id: str, url: str, event_type: str, body: str) -> None:
        signature = "sha256=" + hmac.new(self.settings.webhook_secret.encode(), body.encode(), hashlib.sha256).hexdigest()
        last_error: str | None = None
        response_status: int | None = None
        async with httpx.AsyncClient(follow_redirects=False, timeout=self.settings.webhook_timeout_seconds) as client:
            for attempt in range(1, self.settings.webhook_max_attempts + 1):
                try:
                    response = await client.post(url, content=body, headers={"Content-Type": "application/json", "X-Bridle-Event": event_type, "X-Bridle-Delivery": delivery_id, "X-Bridle-Signature": signature})
                    response_status = response.status_code
                    if 200 <= response.status_code < 300:
                        await self._update(delivery_id, attempt, "delivered", response_status, None)
                        return
                    last_error = f"HTTP {response.status_code}"
                except httpx.HTTPError as exc:
                    last_error = str(exc)[:1000]
                if attempt < self.settings.webhook_max_attempts:
                    delay = min(self.settings.webhook_retry_backoff_seconds * (2 ** (attempt - 1)), self.settings.webhook_retry_backoff_cap_seconds)
                    await asyncio.sleep(delay)
        await self._update(delivery_id, self.settings.webhook_max_attempts, "failed", response_status, last_error)

    async def _update(self, delivery_id: str, attempts: int, status: str, response_status: int | None, error: str | None) -> None:
        async with session_scope() as db:
            delivery = await db.get(WebhookDelivery, delivery_id)
            if delivery is None:
                return
            delivery.attempts, delivery.status, delivery.response_status, delivery.last_error = attempts, status, response_status, error
            delivery.delivered_at = datetime.now(timezone.utc) if status == "delivered" else None
            await db.commit()
