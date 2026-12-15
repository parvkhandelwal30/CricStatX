"""Structured production-oriented JSON logging with request correlation IDs."""

from __future__ import annotations

from contextvars import ContextVar, Token
from datetime import datetime, timezone
import json
import logging
import re
import sys
from typing import Any

API_LOGGER_NAME = "cricstatx.api"
_MANAGED_HANDLER_ATTR = "_cricstatx_api_managed_handler"

_URL_CREDENTIALS_PATTERN = re.compile(
    r"([a-zA-Z][a-zA-Z0-9+.-]*://[^:@/\s]*:)([^@/\s]+)(@)"
)

request_id_ctx: ContextVar[str | None] = ContextVar(
    "cricstatx_request_id", default=None
)


def set_request_id(request_id: str | None) -> Token[str | None]:
    """Bind the current request correlation ID to the active execution context."""

    return request_id_ctx.set(request_id)


def reset_request_id(token: Token[str | None]) -> None:
    """Restore the previous request correlation ID token after request completion."""

    request_id_ctx.reset(token)


def sanitize_log_text(text: str) -> str:
    """Redact credentials from URLs that may appear in database exception strings."""

    return _URL_CREDENTIALS_PATTERN.sub(r"\1***\3", text)


class RequestIdFilter(logging.Filter):
    """Attach the active request correlation ID to every structured log record."""

    def filter(self, record: logging.LogRecord) -> bool:
        if not getattr(record, "request_id", None):
            record.request_id = request_id_ctx.get()
        return True


class StructuredJsonFormatter(logging.Formatter):
    """Render structured single-line JSON logs without exposing sensitive secrets."""

    _EXTRA_FIELDS = (
        "event",
        "method",
        "path",
        "status_code",
        "duration_ms",
        "error_code",
        "read_only_enforced",
        "circuit_state",
        "rate_limit_tier",
    )

    def format(self, record: logging.LogRecord) -> str:
        timestamp = datetime.fromtimestamp(
            record.created, tz=timezone.utc
        ).isoformat(timespec="milliseconds")
        if timestamp.endswith("+00:00"):
            timestamp = f"{timestamp[:-6]}Z"

        payload: dict[str, Any] = {
            "timestamp": timestamp,
            "level": record.levelname,
            "logger": record.name,
            "message": sanitize_log_text(record.getMessage()),
            "request_id": getattr(record, "request_id", None),
        }

        for field_name in self._EXTRA_FIELDS:
            field_value = getattr(record, field_name, None)
            if field_value is not None:
                payload[field_name] = field_value

        if record.exc_info:
            payload["exception"] = sanitize_log_text(
                self.formatException(record.exc_info)
            )

        return json.dumps(payload, separators=(",", ":"), ensure_ascii=True)


def configure_logging(
    level: str = "INFO",
    *,
    json_logs: bool = True,
    logger_name: str = API_LOGGER_NAME,
    db_echo: bool = False,
) -> logging.Logger:
    """
    Configure the CricStatX API logger idempotently without duplicating handlers
    across repeated ``create_app()`` invocations.
    """

    logger = logging.getLogger(logger_name)
    numeric_level = getattr(logging, level.upper(), logging.INFO)
    logger.setLevel(numeric_level)
    logger.propagate = False

    formatter: logging.Formatter
    if json_logs:
        formatter = StructuredJsonFormatter()
    else:
        formatter = logging.Formatter(
            fmt="%(asctime)s | %(levelname)-8s | %(name)s | req=%(request_id)s | %(message)s",
            datefmt="%Y-%m-%dT%H:%M:%S",
        )

    managed_handlers = [
        h for h in logger.handlers if getattr(h, _MANAGED_HANDLER_ATTR, False)
    ]
    if managed_handlers:
        handler = managed_handlers[0]
        handler.setLevel(numeric_level)
        handler.setFormatter(formatter)
    else:
        handler = logging.StreamHandler(sys.stdout)
        setattr(handler, _MANAGED_HANDLER_ATTR, True)
        handler.setLevel(numeric_level)
        handler.setFormatter(formatter)
        handler.addFilter(RequestIdFilter())
        logger.addHandler(handler)

    if not db_echo:
        logging.getLogger("sqlalchemy.engine").setLevel(logging.WARNING)

    return logger
