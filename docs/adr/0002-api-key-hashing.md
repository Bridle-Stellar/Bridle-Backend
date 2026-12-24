# ADR-0002: Store API Keys as SHA-256 Digests

- **Status:** Accepted
- **Date:** 2026-12-20

## Context
Protected routes (`/relay/*`, `/transactions/*`, `/metrics`) authenticate callers using the `X-API-Key` header (or `Authorization: Bearer`). Storing plaintext keys in configuration or backups would expose every active credential if environment config or deployment state leaked.

## Decision
Store only the SHA-256 hex digest of each API key in `BRIDLE_API_KEYS` (never the raw key). In `app/security.py`, `python -m app.security new-key` generates high-entropy keys (`brdl_` plus `secrets.token_urlsafe(32)`). At request time, `hash_api_key()` hashes the incoming key with SHA-256 and `match_api_key()` compares it against every configured digest using `hmac.compare_digest`.

## Consequences & Trade-offs
**Pros**
- **Blast-radius reduction:** A leak of `BRIDLE_API_KEYS` or deployment config does not yield usable plaintext keys.
- **Fast lookups:** SHA-256 is deterministic and inexpensive per request, avoiding slow-hash latency on high-entropy random keys.
- **Simple rotation:** Comma-separated digests allow old and new keys to coexist during transition without decrypting secrets.

**Cons & Trade-offs**
- **No recovery:** Plaintext keys are printed once at creation. Lost keys cannot be retrieved and must be rotated.
- **Fast-hash assumption:** SHA-256 has no salt or work factor; security depends on cryptographic entropy rather than human-chosen values.
- **Operational discipline:** Rotation requires issuing a new key, updating clients, and removing the old digest.

## Compliance
Keep raw API keys out of logs, errors, and metrics. Use `key_id(digest)` (first 12 hex characters of the digest) for log context and per-key rate limiting. Compare digests with `hmac.compare_digest` across all configured digests so timing does not reveal which entry matched.
