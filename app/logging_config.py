"""
Structured logging and request IDs.

Every request gets an ID: the caller's `X-Request-ID` if it is a short,
plain token, otherwise a fresh one. The ID is echoed in the response's
`X-Request-ID` header and attached to every log line written while the
request is handled, so one request can be followed through the logs.

With LOG_FORMAT=json (the default) each line is one JSON object:
    {"ts": ..., "level": ..., "logger": ..., "message": ..., "request_id": ..., ...}

What never reaches the logs: request and response bodies (which carry
authorization-entry XDR), API keys (only a 12-character key id), and
Stellar secret seeds. As a last line of defense, RedactingFilter rewrites
any message that still contains a secret seed or a long base64 run such as
an XDR blob, whoever logged it.
"""

from __future__ import annotations

import contextvars
import json
import logging
import re
import time
import uuid
from collections.abc import Awaitable, Callable
from datetime import datetime, timezone
from typing import Any

from starlette.requests import Request
from starlette.responses import Response

from app.metrics import observe_request

REQUEST_ID_HEADER = "X-Request-ID"

_log_context: contextvars.ContextVar[dict[str, Any] | None] = contextvars.ContextVar("bridle_log_context", default=None)

_VALID_REQUEST_ID = re.compile(r"[A-Za-z0-9._-]{1,128}")
_SECRET_SEED = re.compile(r"\bS[A-Z2-7]{55}\b")
# Base64 runs this long are XDR or other opaque payloads, never something a
# human needs in a log line. Stellar addresses (56 chars) stay readable.
_LONG_BASE64 = re.compile(r"[A-Za-z0-9+/=]{100,}")

# Attributes every LogRecord has; anything else was passed via `extra=`.
_STANDARD_ATTRS = set(vars(logging.LogRecord("", 0, "", 0, "", None, None))) | {"message", "asctime", "color_message"}


def bind_log_context(**fields: Any) -> None:
    """Attach fields to every log line for the rest of the current request.

    Mutates the request's dict in place (rather than setting a new one) so
    the middleware's closing "request" line sees fields bound inside the
    route, which runs in a child task with a copied context."""
    current = _log_context.get()
    if current is None:
        _log_context.set(dict(fields))
    else:
        current.update(fields)


def current_request_id() -> str | None:
    return (_log_context.get() or {}).get("request_id")


def redact(text: str) -> str:
    text = _SECRET_SEED.sub("[redacted secret seed]", text)
    return _LONG_BASE64.sub(lambda m: f"[redacted {len(m.group())} chars]", text)


class RedactingFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        message = record.getMessage()
        cleaned = redact(message)
        if cleaned != message:
            record.msg, record.args = cleaned, None
        if record.exc_info and record.exc_info[1] is not None:
            # Tracebacks are rendered later from exc_info; render now so they can be redacted too.
            record.exc_text = redact(logging.Formatter().formatException(record.exc_info))
            record.exc_info = None
        return True


class ContextFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        for key, value in (_log_context.get() or {}).items():
            if not hasattr(record, key):
                setattr(record, key, value)
        return True


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "ts": datetime.fromtimestamp(record.created, tz=timezone.utc).isoformat(timespec="milliseconds"),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        for key, value in vars(record).items():
            if key not in _STANDARD_ATTRS and not key.startswith("_"):
                payload[key] = value
        if record.exc_text:
            payload["exception"] = record.exc_text
        elif record.exc_info:
            payload["exception"] = redact(self.formatException(record.exc_info))
        return json.dumps(payload, default=str)


class TextFormatter(logging.Formatter):
    def __init__(self) -> None:
        super().__init__("%(asctime)s %(levelname)s %(name)s [%(request_id)s] %(message)s")

    def format(self, record: logging.LogRecord) -> str:
        if not hasattr(record, "request_id"):
            record.request_id = "-"
        return super().format(record)


def configure_logging(level: str = "INFO", fmt: str = "json") -> None:
    handler = logging.StreamHandler()
    handler.setFormatter(JsonFormatter() if fmt == "json" else TextFormatter())
    handler.addFilter(ContextFilter())
    handler.addFilter(RedactingFilter())

    root = logging.getLogger()
    root.handlers = [handler]
    root.setLevel(level.upper())
    # Route uvicorn's own loggers through the same handler. Its access log
    # is switched off: the "request" line below replaces it, and unlike it,
    # never includes query strings.
    for name in ("uvicorn", "uvicorn.error"):
        lg = logging.getLogger(name)
        lg.handlers = []
        lg.propagate = True
    logging.getLogger("uvicorn.access").disabled = True


_request_logger = logging.getLogger("bridle.request")


async def request_context_middleware(request: Request, call_next: Callable[[Request], Awaitable[Response]]) -> Response:
    incoming = request.headers.get(REQUEST_ID_HEADER, "")
    request_id = incoming if _VALID_REQUEST_ID.fullmatch(incoming) else uuid.uuid4().hex
    token = _log_context.set({"request_id": request_id})
    start = time.perf_counter()
    status = 500
    try:
        response = await call_next(request)
        status = response.status_code
        response.headers[REQUEST_ID_HEADER] = request_id
        return response
    finally:
        elapsed = time.perf_counter() - start
        route = request.scope.get("route")
        # The route *template* (e.g. /transactions/{transaction_id}) keeps label values bounded.
        observe_request(request.method, getattr(route, "path", "unmatched"), status, elapsed)
        _request_logger.info(
            "request",
            extra={
                "method": request.method,
                "path": request.url.path,  # path only: query strings are not logged
                "status": status,
                "duration_ms": round(elapsed * 1000, 1),
                "client_ip": request.client.host if request.client else None,
            },
        )
        _log_context.reset(token)
