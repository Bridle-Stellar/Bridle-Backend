"""
Minimal client SDK: wraps an agent's payment call and routes it through a
Bridle relay instead of the destination directly.

Adoption is meant to be close to "one import, one line changed":

    from bridle_sdk import BridleClient

    client = BridleClient(relay_url="https://your-bridle-instance", agent_secret_key="S...")
    result = client.pay(destination="G...", amount="1000000", token="native")

Why this needs the agent's own key (not just an HTTP call): Bridle
Contract requires the *agent* to authorize both the policy check
(check_and_record_spend) and the payment transfer itself via Soroban's
native authorization framework — no key besides the agent's own can
satisfy that. This SDK signs those two authorization entries locally with
`agent_secret_key` and never sends that key anywhere; only the resulting
signatures are sent to the relay. See the backend README's "Auth model"
section for the full rationale. This is the one place this SDK can't be
thinner than it is — everything else about talking to Soroban RPC stays
on the backend, per that same design.

The relay is not trusted to choose what gets signed. Before signing,
`_sign` decodes both entries /relay/prepare returned and refuses (raising
BridleVerificationError) unless they authorize exactly the payment this
agent asked for: the SEP-41 `transfer` of `amount` to `destination` on the
requested token, and the matching `check_and_record_spend`, with no nested
authorizations. Pass `contract_id` (and ideally `network_passphrase`) to also
pin which Bridle Contract instance and network the entries are for.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass

import httpx
from stellar_sdk import Address, Asset, Keypair, scval
from stellar_sdk import xdr as stellar_xdr
from stellar_sdk.auth import authorize_entry

from bridle_sdk import x402
from bridle_sdk._ssrf import SSRFBlockedError, validate_url_not_ssrf
from bridle_sdk.exceptions import BridleAuthError, BridleRateLimited, BridleRejected, BridleUpstreamError, BridleVerificationError
from bridle_sdk.models import PaymentResult
from bridle_sdk.x402 import FetchResult

DEFAULT_TIMEOUT_SECONDS = 10.0


def _response_json(response: httpx.Response, endpoint: str) -> dict:
    try:
        return response.json()
    except ValueError as exc:
        content_type = response.headers.get("content-type", "unknown")
        raise BridleUpstreamError(
            f"Bridle relay returned invalid JSON from {endpoint} (HTTP {response.status_code}, Content-Type: {content_type}); "
            "expected a complete JSON response."
        ) from exc


@dataclass
class PaymentResult:
    """An approved payment, as reported by the relay's /relay/submit."""

    status: str
    transaction_id: str
    destination: str
    amount: str
    token: str
    payment_tx_hash: str | None = None
    contract_tx_hash: str | None = None
    spent_today: float | None = None
    remaining_today: float | None = None


@dataclass
class PreviewSpendResult:
    outcome: str
    reason: str | None = None
    spent_today: int | None = None
    remaining_today: int | None = None


class BridleClient:
    """Pays through a Bridle relay on behalf of one agent.

    Every payment is checked on-chain by the Bridle contract, and what the
    relay returns is verified before it is signed. `pay()` and `fetch()`
    have async variants, `pay_async()` and `fetch_async()`.
    """

    def __init__(
        self,
        relay_url: str,
        agent_secret_key: str,
        timeout: float = DEFAULT_TIMEOUT_SECONDS,
        *,
        contract_id: str | None = None,
        network_passphrase: str | None = None,
        api_key: str | None = None,
    ):
        """
        Args:
            relay_url: Base URL of a running Bridle Backend instance, e.g.
                "https://your-bridle-instance" (no trailing path needed).
            agent_secret_key: Secret seed (S...) for this agent's own
                Stellar keypair — the one registered with Bridle Contract
                via add_agent. Used only to sign locally; never transmitted.
            timeout: Request timeout in seconds per HTTP call. pay() makes
                two (prepare, then submit) — see the backend README's
                latency notes for what's typical per call.
            contract_id: The Bridle Contract instance (C...) this agent is
                registered with. If set, a check_and_record_spend entry for
                any other contract is refused before signing. Recommended:
                without it, a dishonest relay could route the policy check
                to a different contract (the transfer itself is still
                verified either way).
            network_passphrase: If set, a /relay/prepare response for any
                other network is refused before signing.
            api_key: The key the relay's operator issued for this client,
                sent as the X-API-Key header. Required unless the relay
                runs with authentication disabled (development only).
        """
        self._base_url = relay_url.rstrip("/")
        self._agent = Keypair.from_secret(agent_secret_key)
        self._timeout = timeout
        self._contract_id = contract_id
        self._network_passphrase = network_passphrase
        self._headers = {API_KEY_HEADER: api_key} if api_key else {}
        self._api_key = api_key

    @property
    def relay_url(self) -> str:
        """The relay's base URL, without a trailing slash."""
        return self._base_url

    @property
    def api_key(self) -> str | None:
        """The relay API key this client sends, or None if it has none."""
        return self._api_key

    # -- shared async execution ------------------------------------------------------

    async def _pay_async(
        self,
        http: httpx.AsyncClient,
        destination: str,
        amount: str | int,
        token: str,
        resource: str | None,
    ) -> PaymentResult:
        prepared = self._handle_prepare(
            await http.post(f"{self._base_url}/relay/prepare", json=self._prepare_body(destination, amount, token, resource))
        )
        submit_body = self._sign(prepared, destination, amount, token, resource)
        return self._handle_submit(await http.post(f"{self._base_url}/relay/submit", json=submit_body))

    async def _fetch_async(
        self,
        api: httpx.AsyncClient,
        relay: httpx.AsyncClient,
        url: str,
        method: str,
        headers: dict[str, str] | None,
        content: bytes | str | None,
        json: object,
        max_amount: int | None,
    ) -> FetchResult:
        network = self._x402_network()
        first = await api.request(method, url, headers=headers, content=content, json=json)
        if first.status_code != 402:
            return FetchResult(response=first)
        required, requirement = self._x402_requirement(first, network, max_amount)
        prepared = self._handle_x402(
            await relay.post(f"{self._base_url}/relay/x402/prepare", json=self._x402_prepare_body(requirement, url))
        )
        body = self._x402_authorize_body(prepared, requirement, url)
        approval = self._handle_x402(await relay.post(f"{self._base_url}/relay/x402/authorize", json=body))
        payment_header = self._x402_payment_header(required, requirement, prepared)
        paid = await api.request(
            method, url, headers={**(headers or {}), x402.HEADER_PAYMENT_SIGNATURE: payment_header}, content=content, json=json
        )
        return self._x402_result(paid, requirement, approval)

    def preview_spend(self, destination: str, amount: str | int, token: str = "native") -> PreviewSpendResult:
        """Read-only simulation via POST /policy/preview. Does not sign or submit anything."""
        with httpx.Client(timeout=self._timeout, headers=self._headers) as http:
            return self._handle_preview(http.post(f"{self._base_url}/policy/preview", json=self._preview_body(destination, amount, token)))

    async def preview_spend_async(self, destination: str, amount: str | int, token: str = "native") -> PreviewSpendResult:
        """Async variant of preview_spend()."""
        async with httpx.AsyncClient(timeout=self._timeout, headers=self._headers) as http:
            return self._handle_preview(
                await http.post(f"{self._base_url}/policy/preview", json=self._preview_body(destination, amount, token))
            )

    # -- internals ------------------------------------------------------------------

    def _preview_body(self, destination: str, amount: str | int, token: str) -> dict:
        return {
            "agent_public_key": self._agent.public_key,
            "destination": destination,
            "amount": str(amount),
            "token": token,
        }

    def _handle_preview(self, response: httpx.Response) -> PreviewSpendResult:
        _raise_for_access(response)
        if response.status_code != 200:
            raise BridleUpstreamError(response.status_code, response.text)
        body = response.json()
        return PreviewSpendResult(
            outcome=body["outcome"],
            reason=body.get("reason"),
            spent_today=body.get("spent_today"),
            remaining_today=body.get("remaining_today"),
        )

    def _prepare_body(self, destination: str, amount: str | int, token: str, resource: str | None) -> dict:
        return {
            "agent_public_key": self._agent.public_key,
            "destination": destination,
            "amount": str(amount),
            "token": token,
            "resource": resource,
        }

    def _sign(self, prepared: dict, destination: str, amount: str | int, token: str, resource: str | None) -> dict:
        self._verify_prepared(prepared, destination, amount, token)
        signed_spend = authorize_entry(
            prepared["spend_auth_entry_xdr"], self._agent, prepared["spend_valid_until_ledger"], prepared["network_passphrase"]
        )
        signed_transfer = authorize_entry(
            prepared["transfer_auth_entry_xdr"], self._agent, prepared["transfer_valid_until_ledger"], prepared["network_passphrase"]
        )
        return {
            "agent_public_key": self._agent.public_key,
            "destination": destination,
            "amount": str(amount),
            "token": token,
            "resource": resource,
            "spend_auth_entry_xdr": signed_spend.to_xdr(),
            "transfer_auth_entry_xdr": signed_transfer.to_xdr(),
        }

    def _verify_prepared(self, prepared: dict, destination: str, amount: str | int, token: str) -> None:
        """Refuse to sign anything but the payment this agent asked for. See the module docstring."""
        passphrase = prepared["network_passphrase"]
        if self._network_passphrase is not None and passphrase != self._network_passphrase:
            raise BridleVerificationError(f"Relay prepared entries for network {passphrase!r}, expected {self._network_passphrase!r}.")

        agent = self._agent.public_key
        value = int(amount)
        token_contract_id = Asset.native().contract_id(passphrase) if token == "native" else token

        self._verify_spend_entry(prepared["spend_auth_entry_xdr"], destination, token_contract_id, value)

        transfer = _decode_entry(prepared["transfer_auth_entry_xdr"])
        expected_transfer = (token_contract_id, TRANSFER, [agent, destination, value], agent)
        if (transfer.contract_id, transfer.function_name, transfer.args, transfer.authorizer) != expected_transfer:
            raise BridleVerificationError(f"Transfer entry does not match the requested payment: {transfer}")

    def _verify_spend_entry(self, entry_xdr: str, destination: str, token_contract_id: str, value: int) -> None:
        agent = self._agent.public_key
        spend = _decode_entry(entry_xdr)
        expected_spend = (CHECK_AND_RECORD_SPEND, [agent, destination, token_contract_id, value], agent)
        if (spend.function_name, spend.args, spend.authorizer) != expected_spend:
            raise BridleVerificationError(f"Spend entry does not match the requested payment: {spend}")
        if self._contract_id is not None and spend.contract_id != self._contract_id:
            raise BridleVerificationError(f"Spend entry is for contract {spend.contract_id}, expected {self._contract_id}.")

    # -- x402 ------------------------------------------------------------------------
    # See docs/X402_DESIGN.md (backend repo) for the protocol sources and trust model.

    def fetch(
        self,
        url: str,
        method: str = "GET",
        *,
        headers: dict[str, str] | None = None,
        content: bytes | str | None = None,
        json: object = None,
        max_amount: int | None = None,
    ) -> FetchResult:
        """HTTP request that pays an x402 (HTTP 402) demand through Bridle.

        On a 402: parse the x402 v2 requirements, have Bridle pre-check the
        payment and then check and record it on-chain, and only if the
        contract approves, sign the x402 payment and retry once. A Bridle
        rejection raises BridleRejected and nothing is paid. `max_amount`
        (smallest units) refuses larger demands before asking Bridle.

        SSRF Protection: The resolved IP is checked after DNS resolution to
        ensure it is not in a private range (RFC 1918), link-local range
        (RFC 3927), IPv6 special addresses (RFC 4291), or the AWS metadata
        endpoint (169.254.169.254). Redirects are also validated.

        Requires `network_passphrase` on the client. The Bridle API key is
        only ever sent to the relay, never to `url`."""
        self._validate_ssrf(url)
        network = self._x402_network()
        with httpx.Client(timeout=self._timeout) as api, httpx.Client(timeout=self._timeout, headers=self._headers) as relay:
            first = api.request(method, url, headers=headers, content=content, json=json)
            if first.status_code != 402:
                # Validate redirects (httpx follows them by default if follow_redirects=True, but we use default=False)
                self._validate_ssrf(str(first.url))
                return FetchResult(response=first)
            required, requirement = self._x402_requirement(first, network, max_amount)
            prepared = self._handle_x402(relay.post(f"{self._base_url}/relay/x402/prepare", json=self._x402_prepare_body(requirement, url)))
            body = self._x402_authorize_body(prepared, requirement, url)
            approval = self._handle_x402(relay.post(f"{self._base_url}/relay/x402/authorize", json=body))
            payment_header = self._x402_payment_header(required, requirement, prepared)
            paid = api.request(
                method, url, headers={**(headers or {}), x402.HEADER_PAYMENT_SIGNATURE: payment_header}, content=content, json=json
            )
            result = self._x402_result(paid, requirement, approval)
            self._report_settlement(relay, result)
            return result

    @staticmethod
    def _x402_result(paid: httpx.Response, requirement: dict, approval: dict) -> FetchResult:
        settlement = x402.parse_settlement(paid.headers)
        transaction_id = approval["transaction_id"]
        if paid.status_code == 402 or (settlement is not None and settlement.get("success") is False):
            reason = (settlement or {}).get("errorReason") or f"HTTP {paid.status_code}"
            raise x402.X402PaymentFailed(
                f"Paid API did not accept the payment ({reason}). The spend is recorded on-chain as Bridle transaction {transaction_id}.",
                paid.status_code,
                settlement,
                transaction_id,
            )
            result = self._x402_result(paid, requirement, approval)
            await self._report_settlement_async(relay, result)
            return result

    def _x402_network(self) -> str:
        if self._network_passphrase is None:
            raise x402.X402Error("fetch() needs BridleClient(network_passphrase=...) to know which x402 network to pay on.")
        return x402.network_for(self._network_passphrase)

    @staticmethod
    def _validate_ssrf(url: str) -> None:
        """Validate that the URL does not resolve to a private/loopback/metadata IP."""
        try:
            # Extract hostname from URL
            # httpx.URL handles scheme and port correctly
            parsed = httpx.URL(url)
            hostname = parsed.host
            if not hostname:
                raise x402.X402Error(f"Could not parse hostname from URL {url!r}")
            validate_url_not_ssrf(hostname)
        except SSRFBlockedError as exc:
            raise x402.X402Error(str(exc)) from exc
        except x402.X402Error:
            raise
        except Exception as exc:
            # DNS failures or parsing issues are not SSRF issues; wrap and re-raise
            raise x402.X402Error(f"Could not validate URL {url!r}: {exc}") from exc

    @staticmethod
    def _x402_requirement(response: httpx.Response, network: str, max_amount: int | None) -> tuple[dict, dict]:
        required = x402.parse_payment_required(response.headers)
        return required, x402.select_requirement(required, network, max_amount)

    def _x402_prepare_body(self, requirement: dict, url: str) -> dict:
        return {
            "agent_public_key": self._agent.public_key,
            "pay_to": requirement["payTo"],
            "amount": str(requirement["amount"]),
            "asset": requirement["asset"],
            "max_timeout_seconds": int(requirement["maxTimeoutSeconds"]),
            "resource": url,
        }

    def _x402_authorize_body(self, prepared: dict, requirement: dict, url: str) -> dict:
        """Verify and sign only the check_and_record_spend entry."""
        if self._network_passphrase is not None and prepared["network_passphrase"] != self._network_passphrase:
            raise BridleVerificationError(
                f"Relay prepared entries for network {prepared['network_passphrase']!r}, expected {self._network_passphrase!r}."
            )
        self._verify_spend_entry(prepared["spend_auth_entry_xdr"], requirement["payTo"], requirement["asset"], int(requirement["amount"]))
        signed = authorize_entry(
            prepared["spend_auth_entry_xdr"], self._agent, prepared["spend_valid_until_ledger"], prepared["network_passphrase"]
        )
        return {**self._x402_prepare_body(requirement, url), "spend_auth_entry_xdr": signed.to_xdr()}

    def _x402_payment_header(self, required: dict, requirement: dict, prepared: dict) -> str:
        """Runs only after Bridle approved: verify and sign the x402 transfer."""
        transaction_xdr = x402.sign_payment_transaction(prepared, requirement, self._agent)
        return x402.b64_json_encode(x402.build_payment_payload(required, requirement, transaction_xdr))

    @staticmethod
    def _handle_x402(response: httpx.Response) -> dict:
        _raise_for_access(response)
        if response.status_code == 403:
            BridleClient._raise_rejection(response)
        if response.status_code >= 400:
            raise BridleUpstreamError(f"Bridle relay returned {response.status_code} from {response.request.url.path}: {response.text}")
        return _response_json(response, response.request.url.path)

    @staticmethod
    def _x402_result(paid: httpx.Response, requirement: dict, approval: dict) -> FetchResult:
        settlement = x402.parse_settlement(paid.headers)
        transaction_id = approval["transaction_id"]
        if paid.status_code == 402 or (settlement is not None and settlement.get("success") is False):
            reason = (settlement or {}).get("errorReason") or f"HTTP {paid.status_code}"
            raise x402.X402PaymentFailed(
                f"Paid API did not accept the payment ({reason}). The spend is recorded on-chain as Bridle transaction {transaction_id}.",
                paid.status_code,
                settlement,
                transaction_id,
            )
        payment = x402.X402Payment(
            requirement=requirement,
            transaction_id=transaction_id,
            contract_tx_hash=approval.get("contract_tx_hash"),
            settlement=settlement,
            settlement_tx_hash=x402.settlement_tx_hash(settlement),
            spent_today=approval.get("spent_today"),
            remaining_today=approval.get("remaining_today"),
            resource_url=approval.get("resource_url"),
        )
        return FetchResult(response=paid, payment=payment)

    @staticmethod
    def _settlement_body(result: FetchResult) -> dict | None:
        payment = result.payment
        if payment is None or payment.settlement_tx_hash is None:
            return None
        return {"transaction_id": payment.transaction_id, "settlement_tx_hash": payment.settlement_tx_hash}

    def _report_settlement(self, relay: httpx.Client, result: FetchResult) -> None:
        """Best-effort report of the settlement hash back to the relay; the
        payment already happened, so a reporting failure must not hide it."""
        body = self._settlement_body(result)
        if body is None:
            return
        try:
            relay.post(f"{self._base_url}/relay/x402/settlement", json=body)
        except httpx.HTTPError:
            pass

    async def _report_settlement_async(self, relay: httpx.AsyncClient, result: FetchResult) -> None:
        body = self._settlement_body(result)
        if body is None:
            return
        try:
            await relay.post(f"{self._base_url}/relay/x402/settlement", json=body)
        except httpx.HTTPError:
            pass

    @staticmethod
    def _handle_prepare(response: httpx.Response) -> dict:
        _raise_for_access(response)
        if response.status_code == 403:
            _BaseBridleClient._raise_rejection(response)
        if response.status_code >= 400:
            raise BridleUpstreamError(f"Bridle relay returned {response.status_code} from /relay/prepare: {response.text}")
        return _response_json(response, "/relay/prepare")

    @staticmethod
    def _handle_submit(response: httpx.Response) -> PaymentResult:
        _raise_for_access(response)
        if response.status_code == 403:
            _BaseBridleClient._raise_rejection(response)
        if response.status_code >= 400:
            raise BridleUpstreamError(f"Bridle relay returned {response.status_code} from /relay/submit: {response.text}")

        data = _response_json(response, "/relay/submit")
        return PaymentResult(
            status=data["status"],
            transaction_id=data["transaction_id"],
            destination=data["destination"],
            amount=data["amount"],
            token=data["token"],
            payment_tx_hash=data.get("payment_tx_hash"),
            contract_tx_hash=data.get("contract_tx_hash"),
            spent_today=data.get("spent_today"),
            remaining_today=data.get("remaining_today"),
        )

    @staticmethod
    def _raise_rejection(response: httpx.Response) -> None:
        body = _response_json(response, response.request.url.path).get("detail", {})
        rejection = body.get("rejection") or {}
        raise BridleRejected(
            reason=rejection.get("reason", "unknown"),
            message=rejection.get("message", "Payment rejected."),
            transaction_id=body.get("transaction_id"),
        )


class BridleClient(_BaseBridleClient):
    """Synchronous Bridle SDK client (also exposes pay_async/fetch_async)."""

    def pay(self, destination: str, amount: str | int, token: str = "native", resource: str | None = None) -> PaymentResult:
        """Synchronous payment attempt. Raises BridleRejected on policy denial."""
        with httpx.Client(timeout=self._timeout, headers=self._headers) as http:
            prepared = self._handle_prepare(
                http.post(f"{self._base_url}/relay/prepare", json=self._prepare_body(destination, amount, token, resource))
            )
            submit_body = self._sign(prepared, destination, amount, token, resource)
            return self._handle_submit(http.post(f"{self._base_url}/relay/submit", json=submit_body))

    async def pay_async(self, destination: str, amount: str | int, token: str = "native", resource: str | None = None) -> PaymentResult:
        """Async payment attempt, for agent frameworks already running an event loop."""
        async with httpx.AsyncClient(timeout=self._timeout, headers=self._headers) as http:
            return await self._pay_async(http, destination, amount, token, resource)

    def fetch(
        self,
        url: str,
        method: str = "GET",
        *,
        headers: dict[str, str] | None = None,
        content: bytes | str | None = None,
        json: object = None,
        max_amount: int | None = None,
    ) -> FetchResult:
        """HTTP request that pays an x402 (HTTP 402) demand through Bridle.

        On a 402: parse the x402 v2 requirements, have Bridle pre-check the
        payment and then check and record it on-chain, and only if the
        contract approves, sign the x402 payment and retry once. A Bridle
        rejection raises BridleRejected and nothing is paid. `max_amount`
        (smallest units) refuses larger demands before asking Bridle.

        Requires `network_passphrase` on the client. The Bridle API key is
        only ever sent to the relay, never to `url`."""
        network = self._x402_network()
        with httpx.Client(timeout=self._timeout) as api, httpx.Client(timeout=self._timeout, headers=self._headers) as relay:
            first = api.request(method, url, headers=headers, content=content, json=json)
            if first.status_code != 402:
                return FetchResult(response=first)
            required, requirement = self._x402_requirement(first, network, max_amount)
            prepared = self._handle_x402(relay.post(f"{self._base_url}/relay/x402/prepare", json=self._x402_prepare_body(requirement, url)))
            body = self._x402_authorize_body(prepared, requirement, url)
            approval = self._handle_x402(relay.post(f"{self._base_url}/relay/x402/authorize", json=body))
            payment_header = self._x402_payment_header(required, requirement, prepared)
            paid = api.request(
                method, url, headers={**(headers or {}), x402.HEADER_PAYMENT_SIGNATURE: payment_header}, content=content, json=json
            )
            return self._x402_result(paid, requirement, approval)

    async def fetch_async(
        self,
        url: str,
        method: str = "GET",
        *,
        headers: dict[str, str] | None = None,
        content: bytes | str | None = None,
        json: object = None,
        max_amount: int | None = None,
    ) -> FetchResult:
        """Async variant of fetch()."""
        async with (
            httpx.AsyncClient(timeout=self._timeout) as api,
            httpx.AsyncClient(timeout=self._timeout, headers=self._headers) as relay,
        ):
            return await self._fetch_async(api, relay, url, method, headers, content, json, max_amount)


class BridleAsyncClient(_BaseBridleClient):
    """Async Bridle SDK client mirroring the sync BridleClient API."""

    def __init__(
        self,
        relay_url: str,
        agent_secret_key: str,
        timeout: float = DEFAULT_TIMEOUT_SECONDS,
        *,
        contract_id: str | None = None,
        network_passphrase: str | None = None,
        api_key: str | None = None,
    ):
        super().__init__(
            relay_url,
            agent_secret_key,
            timeout=timeout,
            contract_id=contract_id,
            network_passphrase=network_passphrase,
            api_key=api_key,
        )
        self._http: httpx.AsyncClient | None = None

    async def __aenter__(self) -> BridleAsyncClient:
        if self._http is None:
            self._http = httpx.AsyncClient(timeout=self._timeout, headers=self._headers)
        return self

    async def __aexit__(self, *args: object) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        """Close the underlying httpx.AsyncClient if opened via async context manager."""
        if self._http is not None:
            await self._http.aclose()
            self._http = None

    @asynccontextmanager
    async def _relay_client(self) -> AsyncIterator[httpx.AsyncClient]:
        if self._http is not None:
            yield self._http
        else:
            async with httpx.AsyncClient(timeout=self._timeout, headers=self._headers) as http:
                yield http

    async def pay(self, destination: str, amount: str | int, token: str = "native", resource: str | None = None) -> PaymentResult:
        """Async payment attempt. Raises BridleRejected on policy denial."""
        async with self._relay_client() as http:
            return await self._pay_async(http, destination, amount, token, resource)

    async def fetch(
        self,
        url: str,
        method: str = "GET",
        *,
        headers: dict[str, str] | None = None,
        content: bytes | str | None = None,
        json: object = None,
        max_amount: int | None = None,
    ) -> FetchResult:
        """Async HTTP request that pays an x402 (HTTP 402) demand through Bridle."""
        async with httpx.AsyncClient(timeout=self._timeout) as api, self._relay_client() as relay:
            return await self._fetch_async(api, relay, url, method, headers, content, json, max_amount)


def _raise_for_access(response: httpx.Response) -> None:
    """Map the relay's 401 and 429 to specific exceptions. Neither means a
    payment was attempted: nothing was signed or submitted."""
    if response.status_code == 401:
        raise BridleAuthError(f"Bridle relay refused the API key ({response.request.url.path}). Pass api_key= to BridleClient.")
    if response.status_code == 429:
        try:
            retry_after: float | None = float(response.headers.get("Retry-After", ""))
        except ValueError:
            retry_after = None
        raise BridleRateLimited(retry_after)


API_KEY_HEADER = "X-API-Key"
CHECK_AND_RECORD_SPEND = "check_and_record_spend"
TRANSFER = "transfer"


@dataclass(frozen=True)
class _Invocation:
    contract_id: str
    function_name: str
    args: list
    authorizer: str | None


def _decode_entry(entry_xdr: str) -> _Invocation:
    """What an authorization entry commits the signer to. Only a single,
    direct contract call is accepted: an entry with nested authorizations
    (sub-invocations) could authorize more than the call it appears to be."""
    try:
        entry = stellar_xdr.SorobanAuthorizationEntry.from_xdr(entry_xdr)
    except Exception as exc:
        raise BridleVerificationError(f"Relay returned an undecodable authorization entry: {exc}") from exc

    invocation = entry.root_invocation
    if invocation.function.type != stellar_xdr.SorobanAuthorizedFunctionType.SOROBAN_AUTHORIZED_FUNCTION_TYPE_CONTRACT_FN:
        raise BridleVerificationError("Authorization entry is not a contract call.")
    if invocation.sub_invocations:
        raise BridleVerificationError("Authorization entry carries nested authorizations; refusing to sign.")

    call = invocation.function.contract_fn
    credentials = entry.credentials
    if credentials.type == stellar_xdr.SorobanCredentialsType.SOROBAN_CREDENTIALS_ADDRESS:
        authorizer = Address.from_xdr_sc_address(credentials.address.address).address
    elif credentials.type == stellar_xdr.SorobanCredentialsType.SOROBAN_CREDENTIALS_ADDRESS_V2:
        authorizer = Address.from_xdr_sc_address(credentials.address_v2.address).address
    else:
        authorizer = None
    return _Invocation(
        contract_id=Address.from_xdr_sc_address(call.contract_address).address,
        function_name=call.function_name.sc_symbol.decode(),
        args=[_plain(scval.to_native(a)) for a in call.args],
        authorizer=authorizer,
    )


def _plain(value):
    return value.address if isinstance(value, Address) else value
