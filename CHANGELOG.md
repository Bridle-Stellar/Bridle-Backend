# Changelog

All notable changes to Bridle Backend and its SDK (`bridle-sdk`). Both are
versioned together. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

## [0.2.0] - unreleased

Targets Bridle Contract **v0.2.0**. Adds `preview_spend`, `cancel_ownership_transfer`,
`extend_ttl` and changes some event shapes.

### Breaking

- **API keys.** `/relay/*`, `/transactions/*` and `/metrics` require an API
  key in `X-API-Key` (or `Authorization: Bearer`). Keys are configured as
  SHA-256 digests in `BRIDLE_API_KEYS`; create one with
  `python -m app.security new-key`. `GET /policy`, `POST /policy/*`,
  `/health` and `/ready` stay open. `BRIDLE_AUTH_DISABLED=true` turns
  authentication off for development and is refused when
  `BRIDLE_ENV=production`.
- **Rate limits.** Per IP (120/min) and per API key (60/min) by default;
  over the limit answers 429 with `Retry-After`.
- **SDK requires Python 3.10+ and stellar-sdk 15+** (the first release that
  decodes `SOROBAN_CREDENTIALS_ADDRESS_V2` entries). The backend requires
  Python 3.11+.
- **`STELLAR_NETWORK` is removed.** It was never read; an existing value is
  ignored.

### Added

- **`preview_spend`** function and endpoint: simulates `check_and_record_spend`
  without recording on-chain, returning the expected spend outcome so callers
  can decide whether to proceed.
- **`cancel_ownership_transfer`** function and endpoint: cancels a pending
  ownership transfer.
- **`extend_ttl`** function and endpoint: extends the authorization entry TTL
  for a given authorizer.
- x402: `BridleClient.fetch()` / `fetch_async()` pay HTTP 402 (x402 v2,
  Stellar `exact` scheme) APIs after Bridle's on-chain check, through
  `POST /relay/x402/prepare` and `/relay/x402/authorize`. This is a gate
  and a record, not atomic enforcement: see `docs/X402_DESIGN.md`.
  `examples/x402_demo` is a testnet demo.
- `bridle-mcp`, an MCP server (`bridle-sdk[mcp]`), and LangChain and
  CrewAI tools (`bridle-sdk[langchain]`, `bridle-sdk[crewai]`). Payment
  tools are opt-in for MCP. The `mcp` and `crewai` extras cannot be
  installed together (crewai 1.15 requires `mcp<2`).
- `GET /ready` (database, RPC network, contract configuration), separate
  from the `/health` liveness check.
- `GET /metrics` (Prometheus), with route templates, never IDs, as labels.
- Request IDs (`X-Request-ID`) and JSON logs with secret redaction.
- Security headers: `X-Content-Type-Options: nosniff`, and
  `Cache-Control: no-store` on everything but the API docs.
- Alembic migrations, run at startup. A v0.1 database is adopted
  automatically (stamped at the initial revision, then upgraded).
- Dockerfile (non-root, hash-pinned install), `docker-compose.yml` for
  local use, and `docs/DEPLOYMENT.md` (production settings, monitoring,
  SQLite backups).
- SDK: `BridleClient(api_key=...)`, `BridleAuthError` (401) and
  `BridleRateLimited` (429, with `retry_after`).
- SDK API reference, generated from docstrings with pdoc and built in CI.

### Changed

- **Event shapes:** updated data formats for `preview_spend`, `cancel_ownership_transfer`,
  `extend_ttl` events, and some existing events reflect v0.2.0 contract changes.
- Dependencies are bounded in `requirements*.txt` and installed from
  hash-pinned `requirements*.lock` files.
- CI: ruff format, mypy, coverage floor, an SDK-only job on Python
  3.10-3.13, a framework-integrations job, `pip-audit`, Dependabot.
- README: x402 and latency claims corrected (latency figures are now
  measured), Postgres marked untested.

### Removed

- `SorobanContractClient.get_policy_state`, `ErrorResponse` and other
  unused code.

### Compatibility

- v0.1.0 contract calls continue to work via strict parsers that raise
  `SorobanCallError` on missing/wrong fields. New v0.2.0 fields are optional
  in the parsers so v0.1.0 results are not rejected when upgrading RPC endpoints.

[0.2.0]: https://github.com/Bridle-Stellar/Bridle-Backend/compare/6640a7e...v0.2.0
