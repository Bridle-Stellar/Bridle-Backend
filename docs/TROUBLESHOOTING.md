# Troubleshooting

Common setup and runtime errors when running Bridle Backend or `bridle-sdk`,
with the exact error text, cause, and fix.

---

## 1. Python version is too old

**Error**

```text
ERROR: Package 'bridle-sdk' requires a different Python: 3.9.19 not in '>=3.10'
```

Or when running the backend on Python < 3.11:

```text
TypeError: unsupported operand type(s) for |: 'type' and 'NoneType'
```

**Cause**

Bridle Backend targets Python **3.11+** (tested on 3.11–3.13 in CI), and
`bridle-sdk` requires Python **3.10+** (`stellar-sdk` >= 15.0.0 requires
Python >= 3.10). `requirements.lock` is also compiled for Python 3.11+.

**Fix**

Create a virtual environment with Python 3.11 or newer:

```bash
python3.11 -m venv .venv
source .venv/bin/activate
pip install --require-hashes -r requirements.lock
```

---

## 2. `stellar-sdk` is older than 15.0.0

**Error**

```text
AttributeError: type object 'SorobanCredentialsType' has no attribute 'SOROBAN_CREDENTIALS_ADDRESS_V2'
```

Or during installation:

```text
ERROR: Could not find a version that satisfies the requirement stellar-sdk>=15.0.0,<18
```

**Cause**

`stellar-sdk` 15.0.0 is the first release that decodes
`SOROBAN_CREDENTIALS_ADDRESS_V2` authorization entries returned by Soroban
RPC and the Bridle relay. Older versions fail at decode time.

**Fix**

Install from the lock file (for the backend) or upgrade `stellar-sdk` (for
standalone SDK use) on Python 3.10+:

```bash
pip install --require-hashes -r requirements.lock
# or for SDK-only environments:
pip install --upgrade "stellar-sdk>=15.0.0,<18"
```

---

## 3. Raw API key put in `BRIDLE_API_KEYS` instead of its SHA-256 digest

**Error**

```text
pydantic_core._pydantic_core.ValidationError: 1 validation error for Settings
  Value error, BRIDLE_API_KEYS must hold SHA-256 hex digests of keys, not the keys themselves. Generate a key and its digest with: python -m app.security new-key [type=value_error, input_value=..., input_type=dict]
```

**Cause**

The backend never stores usable API keys. `BRIDLE_API_KEYS` only accepts
64-character lowercase SHA-256 hex digests, and startup validation rejects
anything else (such as a raw `brdl_...` key).

**Fix**

Generate a key and its digest, put the **digest** in `.env`, and give the
**key** to your client:

```bash
python -m app.security new-key
```

```env
BRIDLE_API_KEYS=<64-char-sha256-hex-digest>
```

---

## 4. `BRIDLE_AUTH_DISABLED=true` refused in production

**Error**

```text
pydantic_core._pydantic_core.ValidationError: 1 validation error for Settings
  Value error, BRIDLE_AUTH_DISABLED=true is refused when BRIDLE_ENV=production. [type=value_error, input_value=..., input_type=dict]
```

**Cause**

The Docker image defaults to `BRIDLE_ENV=production`, which refuses to start
with authentication disabled.

**Fix**

- For local development, set `BRIDLE_ENV=development` alongside
  `BRIDLE_AUTH_DISABLED=true`.
- For production, remove `BRIDLE_AUTH_DISABLED` (or set it to `false`) and
  configure `BRIDLE_API_KEYS` with at least one SHA-256 digest.

---

## 5. `401 Unauthorized` / `BridleAuthError` on `/relay/*` or `/transactions/*`

**Error**

HTTP response:

```json
{"detail":{"error":"unauthorized","message":"Missing or invalid API key."}}
```

SDK exception:

```text
bridle_sdk.exceptions.BridleAuthError: Bridle relay refused the API key (/relay/prepare). Pass api_key= to BridleClient.
```

**Cause**

Either `BRIDLE_API_KEYS` is empty (so all protected routes return 401), the
client did not send `X-API-Key`, or the key does not match any configured
SHA-256 digest.

**Fix**

1. Generate a key/digest pair with `python -m app.security new-key` and set
   `BRIDLE_API_KEYS=<digest>` on the backend.
2. Pass the raw key to `BridleClient(..., api_key="brdl_...")` or as the
   `X-API-Key` header in HTTP requests.
3. For local-only testing without keys, set `BRIDLE_ENV=development` and
   `BRIDLE_AUTH_DISABLED=true`.

---

## 6. `SOROBAN_RPC_URL` and `NETWORK_PASSPHRASE` point to different networks

**Error**

`GET /ready` returns HTTP `503`:

```json
{
  "status": "not_ready",
  "checks": {
    "database": {"ok": true},
    "rpc": {
      "ok": false,
      "error": "RPC serves 'Public Global Stellar Network ; September 2015' but NETWORK_PASSPHRASE is 'Test SDF Network ; September 2015'."
    },
    "contract": {"ok": true, "contract_id": "C...", "version_check": "unavailable"}
  }
}
```

**Cause**

`SOROBAN_RPC_URL` is serving a different Stellar network than the one
configured in `NETWORK_PASSPHRASE`. Every authorization entry signed for the
wrong passphrase would be rejected on-chain.

**Fix**

Make sure both variables match the same network:

- **Testnet:**
  ```env
  SOROBAN_RPC_URL=https://soroban-testnet.stellar.org
  NETWORK_PASSPHRASE=Test SDF Network ; September 2015
  ```
- **Mainnet:**
  ```env
  SOROBAN_RPC_URL=<your-mainnet-soroban-rpc-url>
  NETWORK_PASSPHRASE=Public Global Stellar Network ; September 2015
  ```

Verify with `curl -s http://localhost:8000/ready`.

---

## 7. `BRIDLE_CONTRACT_ID` is unset or not a valid contract address

**Error**

`GET /ready` returns HTTP `503`:

```json
{
  "status": "not_ready",
  "checks": {
    "contract": {"ok": false, "error": "BRIDLE_CONTRACT_ID is not set."}
  }
}
```

Or if set to a `G...` account address or typo:

```json
{
  "status": "not_ready",
  "checks": {
    "contract": {"ok": false, "error": "BRIDLE_CONTRACT_ID is not a valid contract address."}
  }
}
```

**Cause**

`BRIDLE_CONTRACT_ID` is empty, or it holds a Stellar account public key
(`G...`) or malformed string instead of a Soroban contract ID (`C...`).

**Fix**

Set `BRIDLE_CONTRACT_ID` in `.env` to the deployed Bridle Contract `C...`
address (56-character StrKey contract ID) and restart the backend.

---

## 8. `BridleVerificationError` due to contract or network mismatch

**Error**

```text
bridle_sdk.exceptions.BridleVerificationError: Relay prepared entries for network 'Test SDF Network ; September 2015', expected 'Public Global Stellar Network ; September 2015'.
```

Or:

```text
bridle_sdk.exceptions.BridleVerificationError: Spend entry is for contract CAAA..., expected CBBB....
```

**Cause**

`BridleClient` verifies every unsigned authorization entry returned by
`/relay/prepare` before signing. This error means the relay is configured for
a different `NETWORK_PASSPHRASE` or `BRIDLE_CONTRACT_ID` than what you pinned
on `BridleClient`. Nothing was signed or submitted.

**Fix**

Confirm that `contract_id` and `network_passphrase` passed to `BridleClient`
match the relay's `BRIDLE_CONTRACT_ID` and `NETWORK_PASSPHRASE` (check
`GET /ready`). Never remove pinning to silence this error unless you have
verified why the relay returned a different contract or network.

---

## 9. `BridleClient.fetch()` called without `network_passphrase`

**Error**

```text
bridle_sdk.x402.X402Error: fetch() needs BridleClient(network_passphrase=...) to know which x402 network to pay on.
```

**Cause**

x402 payment requirements identify networks by CAIP-2 ID (`stellar:testnet`
or `stellar:pubnet`). `fetch()` derives that ID from `network_passphrase`,
which is optional for `pay()` but required for `fetch()`.

**Fix**

Pass `network_passphrase` when constructing `BridleClient`:

```python
client = BridleClient(
    relay_url="http://localhost:8000",
    agent_secret_key="S...",
    api_key="brdl_...",
    contract_id="C...",
    network_passphrase="Test SDF Network ; September 2015",
)
```

---

## 10. Invalid Stellar secret key (`Ed25519SecretSeedInvalidError`)

**Error**

```text
stellar_sdk.exceptions.Ed25519SecretSeedInvalidError: Invalid secret seed.
```

**Cause**

`agent_secret_key` (in `BridleClient`) or `RELAYER_SECRET_KEY` (in `.env`)
was given a `G...` public key, a placeholder string (`S...`), or a truncated
seed instead of a valid 56-character `S...` Stellar secret seed.

**Fix**

Provide a valid Stellar secret seed starting with `S`. Remember the two keys
are different:

- `RELAYER_SECRET_KEY` (backend `.env`): funded account that pays network fees.
- `agent_secret_key` (`BridleClient`): the agent's own keypair registered with
  the Bridle Contract via `add_agent`.

---

## 11. `429 Too Many Requests` / `BridleRateLimited` behind a reverse proxy

**Error**

HTTP response:

```json
{"detail":{"error":"rate_limited","message":"Rate limit exceeded.","retry_after":30}}
```

SDK exception:

```text
bridle_sdk.exceptions.BridleRateLimited: Rate limited by the Bridle relay; retry after 30.0s.
```

**Cause**

Either a single client exceeded `RATE_LIMIT_PER_KEY` (default 60/60s) or
`RATE_LIMIT_PER_IP` (default 120/60s), or the backend sits behind a reverse
proxy without `FORWARDED_ALLOW_IPS` configured—so every request looks like it
comes from the proxy's IP and all clients share one IP bucket.

**Fix**

- Wait `Retry-After` seconds before retrying (nothing was signed on 429).
- Behind a reverse proxy, set `FORWARDED_ALLOW_IPS=<proxy-ip>` and run
  uvicorn with `--proxy-headers`.
- If legitimate traffic exceeds the defaults, raise `RATE_LIMIT_PER_IP` or
  `RATE_LIMIT_PER_KEY` in `.env`.

---

## 12. Dependency conflict between `bridle-sdk[mcp]` and `bridle-sdk[crewai]`

**Error**

```text
ERROR: Cannot install bridle-sdk[crewai] and bridle-sdk[mcp] because these package versions have conflicting dependencies.
```

**Cause**

`bridle-mcp` is built on `mcp>=2.3,<3`, while `crewai>=1.15,<2` pins `mcp<2`.
They cannot share a single Python environment.

**Fix**

Install `bridle-sdk[mcp]` in its own virtual environment (since `bridle-mcp`
runs as a standalone stdio process) and keep `bridle-sdk[crewai]` in your
agent's environment.

---

## 13. `ModuleNotFoundError: No module named 'asyncpg'` when using Postgres

**Error**

```text
ModuleNotFoundError: No module named 'asyncpg'
```

**Cause**

`DATABASE_URL` was set to `postgresql+asyncpg://...`, but `asyncpg` is not
included in `requirements.txt` or `requirements.lock` (SQLite via `aiosqlite`
is the default and tested backend; see
[ADR-0001](adr/0001-database.md)).

**Fix**

For local development or supported single-instance deploys, keep the default
SQLite URL (`sqlite+aiosqlite:///./bridle.db`). If you are testing Postgres
explicitly, install `asyncpg` in your environment first (`pip install asyncpg`).
