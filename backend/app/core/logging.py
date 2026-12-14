"""Structured JSON logging with request correlation and secret redaction."""

import json
import logging
import re
from contextvars import ContextVar
from datetime import UTC, datetime
from typing import Any

request_id_ctx: ContextVar[str | None] = ContextVar("request_id", default=None)

_SENSITIVE_KEY_PARTS = (
    "password",
    "secret",
    "token",
    "api_key",
    "apikey",
    "pepper",
    "authorization",
    "credential",
    "private_key",
)

_URL_CREDENTIALS_RE = re.compile(r"://([^:/@\s]+):([^@\s]+)@")
_BEARER_RE = re.compile(r"(Bearer\s+)[A-Za-z0-9\-._~+/]+=*", re.IGNORECASE)


def redact_string(value: str) -> str:
    """Mask inline URL credentials and bearer tokens in log strings."""
    masked = _URL_CREDENTIALS_RE.sub(r"://\1:[REDACTED]@", value)
    return _BEARER_RE.sub(r"\1[REDACTED]", masked)


def sanitize_log_data(data: Any) -> Any:
    """Recursively redact sensitive keys and credential patterns."""
    if isinstance(data, dict):
        sanitized: dict[str, Any] = {}
        for key, val in data.items():
            key_lower = str(key).lower()
            if any(part in key_lower for part in _SENSITIVE_KEY_PARTS):
                sanitized[key] = "[REDACTED]"
            else:
                sanitized[key] = sanitize_log_data(val)
        return sanitized
    if isinstance(data, (list, tuple)):
        return [sanitize_log_data(item) for item in data]
    if isinstance(data, str):
        return redact_string(data)
    return data


class JsonLogFormatter(logging.Formatter):
    """Format log records as single-line JSON objects."""

    _RESERVED_ATTRS = frozenset(logging.LogRecord("", 0, "", 0, "", (), None).__dict__.keys())

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "timestamp": datetime.now(UTC).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": redact_string(record.getMessage()),
        }
        req_id = request_id_ctx.get()
        if req_id:
            payload["request_id"] = req_id

        extra = {
            key: value
            for key, value in record.__dict__.items()
            if key not in self._RESERVED_ATTRS and key != "message"
        }
        if extra:
            payload["context"] = sanitize_log_data(extra)

        if record.exc_info:
            payload["exception"] = redact_string(self.formatException(record.exc_info))

        return json.dumps(payload, default=str)


def configure_logging(log_level: str = "INFO") -> None:
    """Configure root and application logging handlers."""
    handler = logging.StreamHandler()
    handler.setFormatter(JsonLogFormatter())

    root_logger = logging.getLogger()
    root_logger.handlers.clear()
    root_logger.addHandler(handler)
    root_logger.setLevel(getattr(logging, log_level.upper(), logging.INFO))

    logging.getLogger("uvicorn.access").setLevel(logging.WARNING)
