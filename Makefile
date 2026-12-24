# Shortcuts for the common development tasks. Each target runs the same
# command as CI (.github/workflows/ci.yml) or CONTRIBUTING.md.

PYTHON ?= python

.PHONY: install test lint type-check run

# Install the same locked toolchain CI uses, plus the local SDK.
install:
	$(PYTHON) -m pip install --require-hashes -r requirements-dev.lock
	$(PYTHON) -m pip install --no-deps -e sdk/

# Same checks as CI's "Lint" and "Format" steps.
lint:
	ruff check .
	ruff format --check .

# Same check as CI's "Type check" step (config in mypy.ini).
type-check:
	mypy

# Same as CI's "Test with coverage" step. The sync worker is off so the
# tests never touch a real network.
test:
	SYNC_WORKER_ENABLED=false pytest --cov --cov-report=term

# Run the API locally with reload, as in the README's Setup section.
run:
	$(PYTHON) -m uvicorn app.main:app --reload
