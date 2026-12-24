# Bridle Backend Documentation

Index of documentation in `docs/`.

| Document | Description | Audience |
| --- | --- | --- |
| [API.md](./API.md) | Human-written reference for all HTTP routes in `app/routers/`. | API consumers, integrators |
| [ARCHITECTURE.md](./ARCHITECTURE.md) | Detailed sequence flows and component interactions for the relay and services. | Backend engineers, contributors |
| [ARCHITECTURE_OVERVIEW.md](./ARCHITECTURE_OVERVIEW.md) | High-level overview diagram of how Bridle Backend connects agents, dashboard, and Soroban. | New contributors, architects |
| [DEPLOYMENT.md](./DEPLOYMENT.md) | Container deployment, production settings, reverse proxy, metrics, and SQLite backups. | Operators, DevOps engineers |
| [ERRORS.md](./ERRORS.md) | Catalogue mapping HTTP status codes, rejection reasons, and SDK exceptions to causes and fixes. | Backend engineers, integrators |
| [FAQ.md](./FAQ.md) | Frequently asked questions for operators and integrators. | Operators, integrators |
| [FRONTEND_HANDOFF.md](./FRONTEND_HANDOFF.md) | Breaking changes and integration notes for Bridle Frontend (0.1.0 to 0.2.0). | Frontend engineers |
| [GLOSSARY.md](./GLOSSARY.md) | Definitions of Bridle, Soroban, and x402 terms used across the repo. | All readers |
| [INTEGRATION_TESTING.md](./INTEGRATION_TESTING.md) | Guide to running backend integration tests against a real Stellar testnet contract. | Backend engineers, QA |
| [QUICKSTART.md](./QUICKSTART.md) | Your first 10 minutes with Bridle Backend and the Python SDK. | New developers, integrators |
| [X402_DESIGN.md](./X402_DESIGN.md) | Design overview and limits of the x402 payment flow. | Backend engineers, integrators |
| [adr/0002-api-key-hashing.md](./adr/0002-api-key-hashing.md) | ADR explaining why API keys are stored as SHA-256 digests and the rotation trade-offs. | Backend engineers, security reviewers |
| [adr/0003-x402-gate-and-record.md](./adr/0003-x402-gate-and-record.md) | ADR explaining why x402 uses gate-and-record instead of atomic enforcement. | Backend engineers, architects |
| [translations/ha/QUICKSTART.md](./translations/ha/QUICKSTART.md) | Hausa translation of the Quick Start guide. | Hausa-speaking builders and contributors |
