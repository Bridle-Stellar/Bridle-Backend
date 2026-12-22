# Bridle Backend container image.
#   docker build -t bridle-backend .
#   docker run --env-file .env -p 8000:8000 -v bridle-data:/data bridle-backend
# Can run with a read-only root filesystem: mount a volume on /data and a
# writable tmpfs on /tmp. See docs/DEPLOYMENT.md.
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app

# Exact, hash-checked dependencies first, so code changes reuse this layer.
COPY requirements.lock ./
RUN pip install --require-hashes -r requirements.lock

COPY alembic.ini ./
COPY migrations ./migrations
COPY app ./app

# Run as an unprivileged user. The only writable paths are:
#   /data  persistent volume for the SQLite database
#   /tmp   ephemeral tmpfs (SQLite temp files, library scratch space)
RUN groupadd --system --gid 10001 bridle \
    && useradd --system --uid 10001 --gid bridle --no-create-home --shell /usr/sbin/nologin bridle \
    && mkdir -p /data /tmp && chown bridle:bridle /data && chmod 1777 /tmp

USER bridle

ENV BRIDLE_ENV=production \
    DATABASE_URL=sqlite+aiosqlite:////data/bridle.db \
    LOG_FORMAT=json \
    HOME=/tmp \
    TMPDIR=/tmp

EXPOSE 8000

# Liveness only: /ready also depends on the RPC endpoint, and an RPC outage
# should not mark the container unhealthy and get it restarted.
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=4)"]

# One worker: rate limits and the sync worker are per process, and SQLite
# has a single writer. --proxy-headers is uvicorn's default; set
# FORWARDED_ALLOW_IPS to your proxy's address so client IPs are real.
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "1"]
