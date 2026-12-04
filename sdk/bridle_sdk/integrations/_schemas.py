"""Argument schemas shared by the framework adapters (pydantic models)."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

from bridle_sdk.tools import MAX_PAGE


class GetPolicyArgs(BaseModel):
    fresh: bool = Field(default=False, description="Bypass the relay's short cache and read the chain now.")


class NoArgs(BaseModel):
    pass


class ListTransactionsArgs(BaseModel):
    status: Literal["approved", "rejected"] | None = Field(default=None, description="Only approved or only rejected attempts.")
    limit: int = Field(default=20, ge=1, le=MAX_PAGE, description="How many to return, newest first.")


class PayArgs(BaseModel):
    destination: str = Field(description="Stellar address (G... or C...) to pay.")
    amount: int = Field(gt=0, description="Amount in the token's smallest unit (10000000 = 1.0 XLM or USDC).")
    token: str = Field(default="native", description='"native" for XLM, or a SEP-41 token contract ID (C...).')
    resource: str | None = Field(default=None, description="Optional note recorded with the payment.")


class FetchPaidUrlArgs(BaseModel):
    url: str = Field(description="The http(s) URL to GET.")
    max_amount: int = Field(gt=0, description="Most you will pay for this request, in the token's smallest unit.")


ARGS: dict[str, type[BaseModel]] = {
    "get_policy": GetPolicyArgs,
    "get_spend_summary": NoArgs,
    "list_transactions": ListTransactionsArgs,
    "pay": PayArgs,
    "fetch_paid_url": FetchPaidUrlArgs,
}
