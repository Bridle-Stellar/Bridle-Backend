"""Typed Pydantic models returned by the Bridle SDK."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict


class BridleModel(BaseModel):
    """SDK response base with forward-compatible handling of extra fields."""

    model_config = ConfigDict(extra="ignore")


class PaymentResult(BridleModel):
    """Result of a relay payment attempt."""

    status: str
    transaction_id: str
    destination: str
    amount: str
    token: str
    payment_tx_hash: str | None = None
    contract_tx_hash: str | None = None
    spent_today: float | None = None
    remaining_today: float | None = None


class X402Payment(BridleModel):
    """Details of a payment made while completing an x402 request."""

    requirement: dict[str, Any]
    transaction_id: str
    contract_tx_hash: str | None = None
    settlement: dict[str, Any] | None = None
    spent_today: float | None = None
    remaining_today: float | None = None
