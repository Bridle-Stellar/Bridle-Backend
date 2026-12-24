[Read this in English](../../../README.md)

> **Lura (Note for review):** Wannan fassarar Hausa ce ta sashen Quick Start / Setup daga `README.md`. Don Allah mai magana da Hausa sosai ya duba ya tabbatar da daidaiton fassarar yayin PR review.

# Farawa Cikin Sauri (Quick Start) — Bridle Backend

Wannan jagorar tana nuna yadda ake saita da gudanar da **Bridle Backend** a kan kwamfutarka (local), tare da saurin gwajin client SDK da Docker.

## Abubuwan da Ake Bukata (Prerequisites)

- **Python 3.11+** (tare da `pip`)
- **Git**
- **Docker** da Docker Compose (na zaɓi, idan kana son guduwa a cikin container)
- **Stellar / Soroban** testnet RPC URL da `BRIDLE_CONTRACT_ID` da `RELAYER_SECRET_KEY`

## 1. Saita Virtual Environment da Kafa Dependencies

Ƙirƙiri virtual environment, kunna shi, sannan ka girka fakitin Python da hash-pinning:

```bash
python -m venv .venv
source .venv/bin/activate   # ko .venv\Scripts\activate a Windows
pip install --require-hashes -r requirements.lock
pip install --no-deps -e sdk/  # na zaɓi, don haɓaka SDK a local
```

## 2. Saita Fayil ɗin Environment (`.env`) da API Key

Kwafi `.env.example` zuwa `.env`, sannan ka gyara mafi ƙarancin zaɓuɓɓuka masu mahimmanci (`BRIDLE_CONTRACT_ID` da `RELAYER_SECRET_KEY`):

```bash
cp .env.example .env
# Gyara .env: aƙalla ka saita BRIDLE_CONTRACT_ID da RELAYER_SECRET_KEY
python -m app.security new-key   # yana buga API key don clients da digest don BRIDLE_API_KEYS
```

Saka digest ɗin da aka buga a cikin `BRIDLE_API_KEYS` (ba ainihin API key ɗin ba), kuma ka bai wa client ainihin key ɗin don ya aika a matsayin header `X-API-Key`.

## 3. Fara Sabar API (FastAPI)

```bash
uvicorn app.main:app --reload
```

Bayan sabar ta tashi, buɗe http://127.0.0.1:8000/docs don ganin takardun OpenAPI masu mu'amala (interactive) da gwada endpoints.

Database schema yana gudana ta hanyar Alembic migrations (`migrations/`), wanda app ɗin ke amfani da shi ta atomatik yayin farawa.

## 4. Gudanarwa da Docker (Na Zaɓi)

Idan kana son gudanar da backend ɗin ta Docker a local:

```bash
docker compose up --build
```

Don saitin production, reverse proxy, Prometheus metrics a `GET /metrics`, da backups na SQLite, duba [docs/DEPLOYMENT.md](../../DEPLOYMENT.md).

## 5. Gwajin Biyan Kuɗi Mai Kula da Dokoki (Python SDK)

Misalin yadda ake amfani da `BridleClient` don aika biyan kuɗi ta endpoint `/relay/prepare` da `/relay/submit`:

```python
from bridle_sdk import BridleClient, BridleRejected

client = BridleClient(
    relay_url="http://localhost:8000",
    agent_secret_key="S...",
    api_key="brdl_...",  # daga operator, ana aikawa a matsayin X-API-Key
    contract_id="C...",
    network_passphrase="Test SDF Network ; September 2015",
)
try:
    result = client.pay(destination="GDEST...", amount="1000000", token="native")
    print(result.payment_tx_hash)
except BridleRejected as e:
    print(e.reason, e.message)  # misali: "daily_cap_exceeded"
```

## 6. Gudanar da Gwaje-gwaje (Testing)

Don gudanar da checks na code quality, type checking, da `pytest`:

```bash
pip install --require-hashes -r requirements-dev.lock
pip install --no-deps -e sdk/
ruff check . && ruff format --check .
mypy
pytest --cov
```

Don ƙarin takardu, ADRs, da jagororin ginin tsarin, duba [docs/README.md](../../README.md).
