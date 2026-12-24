from bridle_sdk.client import BridleClient
"""
Python client SDK for Bridle: route an AI agent's payments through a relay
that checks each one against an on-chain spending policy.

Start with `BridleClient`: `pay()` makes a payment and `fetch()` calls an
API that may demand an x402 payment. A policy denial raises
`BridleRejected`. See the README in `sdk/` for installation and examples.
"""

from bridle_sdk.client import BridleClient, PaymentResult
from bridle_sdk.exceptions import BridleAuthError, BridleRateLimited, BridleRejected, BridleUpstreamError, BridleVerificationError
from bridle_sdk.models import PaymentResult, X402Payment
from bridle_sdk.x402 import FetchResult, X402Error, X402PaymentFailed

__all__ = [
    "BridleAsyncClient",
    "BridleAuthError",
    "BridleClient",
    "BridleRateLimited",
    "BridleRejected",
    "BridleUpstreamError",
    "BridleVerificationError",
    "decimal_to_stroops",
    "FetchResult",
    "PaymentResult",
    "X402Error",
    "X402Payment",
    "X402PaymentFailed",
    "stroops_to_decimal",
]
