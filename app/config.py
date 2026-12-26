"""
Central runtime configuration for Bridle Backend.

Everything that differs between a dev laptop, a testnet deployment, and a
future mainnet deployment lives here, sourced from environment variables
(see .env.example). Nothing in this module should ever hold a literal
secret or network-specific value — that defeats the point.
"""


import re
from functools import lru_cache
from typing import Literal
from urllib.parse import urlsplit

from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    # hide_input_in_errors: a validation error must never echo env values such as RELAYER_SECRET_KEY.
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore", hide_input_in_errors=True)

    # --- Stellar / Soroban -------------------------------------------------
    soroban_rpc_url: str = Field(
        default="https://soroban-testnet.stellar.org",
        description="Soroban RPC endpoint used for all contract reads, simulation, and submission.",
    )
    network_passphrase: str = Field(
        default="Test SDF Network ; September 2015",
        description="Network passphrase of the network soroban_rpc_url serves; GET /ready checks they match.",
    )
    bridle_contract_id: str = Field(
        default="",
        description="Contract ID of the deployed Bridle Contract instance this backend guards.",
    )
    expected_contract_version: str = Field(
        default="0.2.0",
        description="Expected Bridle Contract version returned by version(). Empty skips the version equality check.",
    )
    expected_contract_interface: str = Field(
        default="",
        description="Optional expected interface returned by supported_interface(). Empty skips the interface equality check.",
    )
    contract_version_mismatch_action: Literal["warn", "fail"] = Field(
        default="warn",
        description=(
            "Action when the deployed contract's version/interface does not match expected config "
            "(or cannot be read): 'warn' logs a warning; 'fail' fails startup and marks GET /ready as not_ready."
        ),
    )

    # --- Relayer signing key -------------------------------------------------
    # AUTH MODEL (confirmed against Bridle Contract's README — see this repo's
    # README "Auth model" section for the full explanation):
    #   check_and_record_spend and the SEP-41 transfer that follows it both
    #   require the *agent's* Soroban authorization (agent.require_auth()),
    #   not the relayer's. This key never authorizes a spend and is never the
    #   "from" of a transfer — it exists purely to submit transactions and
    #   pay their network fee as the source account, using authorization
    #   entries the agent has already signed with its own key (see
    #   app/services/soroban_client.py). A compromised relayer key can waste
    #   this account's XLM on fees; it cannot move funds or approve spends on
    #   its own.
    relayer_secret_key: str = Field(
        default="",
        description="Secret seed (S...) for the relayer's fee-paying Stellar account. Never commit a real value.",
    )

    # --- Database -------------------------------------------------------------
    database_url: str = Field(
        default="sqlite+aiosqlite:///./bridle.db",
        description=(
            "SQLAlchemy async database URL. Defaults to a local SQLite file for zero-dependency "
            "setup. Swap to e.g. postgresql+asyncpg://user:pass@host/db for production — the data "
            "layer (app/database.py, app/models.py) is written against SQLAlchemy's async ORM and "
            "does not assume SQLite-specific behavior."
        ),
    )

    db_auto_migrate: bool = Field(
        default=True,
        description=(
            "Run Alembic migrations to the latest revision at startup (and adopt a v0.1 database). "
            "Set to false to run `alembic upgrade head` as a separate deploy step instead."
        ),
    )

    # --- Policy pre-check cache -------------------------------------------------
    policy_cache_ttl_seconds: float = Field(
        default=2.0,
        gt=0,
        description=(
            "How long a fetched policy snapshot (allowlist, caps, kill switch, current spend) is "
            "reused before re-reading it from the chain. This is a latency optimization for the "
            "local pre-check only — the on-chain check_and_record_spend call is always the final "
            "authority and is never skipped or cached."
        ),
    )

    auth_entry_validity_ledgers: int = Field(
        default=60,
        ge=1,
        description=(
            "How many ledgers past the current one a prepared authorization entry stays valid "
            "for (~5 minutes at Stellar's ~5s ledger close time). This is the window an agent has "
            "to sign and return an entry from /relay/prepare before it expires; the network itself "
            "enforces the expiration at submission, so this is a UX/latency budget, not a security "
            "control."
        ),
    )

    # --- Sync worker -------------------------------------------------------------
    sync_poll_interval_seconds: float = Field(
        default=5.0,
        gt=0,
        description=(
            "How often the background worker polls the contract for new events. Lower values "
            "shrink the window where an out-of-band spend (e.g. manual CLI testing) is missing "
            "from the local log; higher values reduce RPC load. 5s is a reasonable default for "
            "testnet development."
        ),
    )
    sync_worker_enabled: bool = Field(
        default=True,
        description="Set to false to disable the background event-sync worker (e.g. in tests).",
    )

    # --- HTTP service -------------------------------------------------------------
    cors_allow_origins: str = Field(
        default="",
        description=(
            "Comma-separated list of origins allowed to call this API (e.g. the dashboard's URL). "
            "Defaults to empty (no cross-origin requests allowed). '*' is refused in production and "
            "cannot be combined with CORS_ALLOW_CREDENTIALS=true."
        ),
    )
    cors_allow_credentials: bool = Field(
        default=False,
        description="Allow credentials (cookies/Authorization headers) on cross-origin requests. Cannot be true when CORS_ALLOW_ORIGINS contains '*'.",
    )
    request_timeout_seconds: float = Field(
        default=8.0,
        gt=0,
        description=(
            "Overall budget for a single /relay call, including RPC round trips. This sits in a "
            "payment hot path: a typical Soroban RPC round trip on testnet is 200-800ms, and a "
            "relay call makes at most two of them (policy read + check_and_record_spend), so a "
            "healthy call should complete well under this budget. Treat repeated near-timeout "
            "calls as a signal to investigate RPC latency, not to raise this number."
        ),
    )
    max_request_body_bytes: int = Field(
        default=1_048_576,
        ge=1,
        description="Maximum allowed HTTP request body size in bytes (default 1 MiB). Larger bodies are rejected with 413.",
    )

    # --- Deployment environment -----------------------------------------------------
    bridle_env: Literal["development", "test", "production"] = Field(
        default="development",
        description="Deployment environment. 'production' refuses unsafe switches such as BRIDLE_AUTH_DISABLED.",
    )

    # --- API authentication -----------------------------------------------------------
    # Clients send their key in the X-API-Key header. This service stores only
    # SHA-256 digests of the keys (generate a key and its digest with
    # `python -m app.security new-key`), so a leaked environment does not leak
    # usable keys. Protected: /relay/* and /transactions/*.
    bridle_api_keys: str = Field(
        default="",
        description=(
            "Comma-separated SHA-256 hex digests of the API keys allowed to call protected routes. "
            "Empty means no key is valid: protected routes answer 401 until one is configured."
        ),
    )
    bridle_api_key_scopes: str = Field(
        default="",
        description=(
            "Comma-separated digest:scope pairs that assign a scope to specific keys. "
            "Format: '<64-hex-digest>:<scope>,<64-hex-digest>:<scope>,...' "
            "where scope is one of 'read', 'relay', or 'admin'. "
            "Any key not listed here gets the default scope 'read' (least privilege). "
            "Example: 'abc123...:<64-chars>:relay,def456...:<64-chars>:admin'"
        ),
    )
    bridle_auth_disabled: bool = Field(
        default=False,
        description="Development only: skip API key checks. Logged as a warning at startup and refused when BRIDLE_ENV=production.",
    )

    # --- Rate limiting -----------------------------------------------------------------
    # In-memory token buckets, per process. Running several worker processes
    # multiplies the effective limit by the number of workers.
    rate_limit_enabled: bool = Field(default=True, description="Set to false to turn rate limiting off entirely.")
    rate_limit_per_ip: int = Field(
        default=120,
        ge=1,
        description="Requests per client IP per rate_limit_window_seconds, on every route except /health and /ready.",
    )
    rate_limit_per_key: int = Field(
        default=60,
        ge=1,
        description="Requests per API key per rate_limit_window_seconds, on protected routes.",
    )
    rate_limit_window_seconds: float = Field(default=60.0, gt=0, description="Window the two limits above are measured over.")

    ready_check_timeout_seconds: float = Field(default=3.0, gt=0, description="Time budget for each dependency check in GET /ready.")
    ready_ledger_clock_drift_threshold_seconds: float = Field(
        default=30.0,
        ge=0,
        description="Maximum absolute difference between server UTC time and latest ledger close time before GET /ready fails.",
    )
    ready_cache_seconds: float = Field(
        default=2.0,
        ge=0,
        description="GET /ready reuses its last result for this long, so frequent probes don't each cost an RPC call.",
    )

    # --- Relay idempotency -------------------------------------------------------------
    idempotency_ttl_seconds: float = Field(
        default=86400.0,
        gt=0,
        description="How long (in seconds) an Idempotency-Key result is retained for relay retries (default 24 hours).",
    )

    metrics_enabled: bool = Field(default=True, description="Serve Prometheus metrics at GET /metrics (API key required).")

    # --- outbound contract-event webhooks -----------------------------------------
    webhook_enabled: bool = Field(default=False, description="Enable outbound webhooks for rejected spends and kill-switch changes.")
    webhook_urls: str = Field(default="", description="Comma-separated HTTP(S) webhook URLs. Disabled by default.")
    webhook_secret: str = Field(default="", description="Secret used to HMAC-sign webhook payloads. Required when webhooks are enabled.")
    webhook_timeout_seconds: float = Field(default=5.0, gt=0, description="Per-attempt timeout for an outbound webhook request.")
    webhook_max_attempts: int = Field(default=4, ge=1, le=10, description="Maximum delivery attempts per configured webhook URL.")
    webhook_retry_backoff_seconds: float = Field(default=1.0, ge=0, description="Initial exponential retry delay for failed webhook deliveries.")
    webhook_retry_backoff_cap_seconds: float = Field(default=30.0, ge=0, description="Maximum delay between webhook retries.")

    # --- Logging -------------------------------------------------------------------------
    log_level: str = Field(default="INFO", description="Root log level (DEBUG, INFO, WARNING, ...).")
    log_format: Literal["json", "text"] = Field(
        default="json", description="'json' for one JSON object per line; 'text' for local reading."
    )

    # --- Build info ----------------------------------------------------------------------
    git_commit_sha: str | None = Field(
        default=None,
        description="Git commit SHA of the running build, served by GET /version.",
    )

    @model_validator(mode="after")
    def _check_safety(self) -> "Settings":
        rpc_url = urlsplit(self.soroban_rpc_url)
        if rpc_url.scheme not in {"http", "https"} or not rpc_url.hostname:
            raise ValueError("SOROBAN_RPC_URL must be a valid HTTP or HTTPS URL.")
        if self.bridle_auth_disabled and self.bridle_env == "production":
            raise ValueError("BRIDLE_AUTH_DISABLED=true is refused when BRIDLE_ENV=production.")
        if self.webhook_enabled and (not self.webhook_urls_list or not self.webhook_secret):
            raise ValueError("WEBHOOK_ENABLED=true requires WEBHOOK_URLS and WEBHOOK_SECRET.")
        if "*" in self.cors_origins_list:
            if self.cors_allow_credentials:
                raise ValueError("CORS_ALLOW_ORIGINS cannot contain '*' when CORS_ALLOW_CREDENTIALS=true.")
            if self.bridle_env == "production":
                raise ValueError("CORS_ALLOW_ORIGINS='*' is refused when BRIDLE_ENV=production. Set explicit origins.")
        for digest in self.api_key_digests:
            if not _SHA256_HEX.fullmatch(digest):
                raise ValueError(
                    "BRIDLE_API_KEYS must hold SHA-256 hex digests of keys, not the keys themselves. "
                    "Generate a key and its digest with: python -m app.security new-key"
                )
        # Validate the scope map entries.
        for entry in self._raw_scope_entries():
            digest, _, scope_str = entry.rpartition(":")
            if not _SHA256_HEX.fullmatch(digest.strip()):
                raise ValueError(
                    f"BRIDLE_API_KEY_SCOPES entry {entry!r}: the digest part must be a 64-character "
                    "SHA-256 hex string. Format: '<digest>:<scope>'."
                )
            if scope_str.strip() not in _VALID_SCOPES:
                raise ValueError(f"BRIDLE_API_KEY_SCOPES entry {entry!r}: scope must be one of {sorted(_VALID_SCOPES)}.")
        return self

    @property
    def cors_origins_list(self) -> list[str]:
        return [o.strip() for o in self.cors_allow_origins.split(",") if o.strip()]

    @property
    def webhook_urls_list(self) -> list[str]:
        return [url.strip() for url in self.webhook_urls.split(",") if url.strip()]

    @property
    def api_key_digests(self) -> list[str]:
        return [d.strip().lower() for d in self.bridle_api_keys.split(",") if d.strip()]

    def _raw_scope_entries(self) -> list[str]:
        return [e.strip() for e in self.bridle_api_key_scopes.split(",") if e.strip()]

    @property
    def api_key_scope_map(self) -> "dict[str, Any]":
        """Map from digest (lowercase) to KeyScope.  Import is local to avoid a
        circular import between config and security."""
        from app.security import KeyScope  # noqa: PLC0415

        result: dict[str, KeyScope] = {}
        for entry in self._raw_scope_entries():
            digest, _, scope_str = entry.rpartition(":")
            result[digest.strip().lower()] = KeyScope(scope_str.strip().lower())
        return result


_SHA256_HEX = re.compile(r"[0-9a-f]{64}")
_VALID_SCOPES = {"read", "relay", "admin"}


@lru_cache
def get_settings() -> Settings:
    """Settings are cached for process lifetime; tests override via dependency_overrides."""
    return Settings()
