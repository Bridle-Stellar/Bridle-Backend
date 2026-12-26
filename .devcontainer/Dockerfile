FROM python:3.12.8-slim-bookworm

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /workspaces/Bridle-Backend

RUN apt-get update \
    && apt-get install --no-install-recommends --yes git ca-certificates \
    && rm -rf /var/lib/apt/lists/*

COPY requirements-dev.lock ./
RUN python -m pip install --require-hashes -r requirements-dev.lock

COPY sdk ./sdk
RUN python -m pip install --no-deps -e sdk/
