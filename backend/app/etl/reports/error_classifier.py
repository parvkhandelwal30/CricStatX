from __future__ import annotations

import errno
import json
import re

from sqlalchemy.exc import (
    ArgumentError,
    DataError,
    DisconnectionError,
    IntegrityError,
    InterfaceError,
    InvalidRequestError,
    NoSuchTableError,
    OperationalError,
    ProgrammingError,
)
import yaml

from app.etl.models.import_report import ErrorCategory, ImportErrorDetail
from app.etl.validators.errors import ETLValidationError

_URI_CREDENTIAL_RE = re.compile(
    r"([a-zA-Z][a-zA-Z0-9+.-]*://[^:/\s@]*:)([^@/\s]+)(@)"
)
_KV_SECRET_RE = re.compile(
    r"""(?i)\b(password|passwd|pwd|secret|token)\s*=\s*(?:'[^']*'|"[^"]*"|[^\s,;'\"]+)"""
)

_TRANSIENT_ERRNOS = frozenset(
    code
    for name in (
        "EAGAIN",
        "EWOULDBLOCK",
        "EBUSY",
        "ETIMEDOUT",
        "ECONNRESET",
        "EINTR",
    )
    if (code := getattr(errno, name, None)) is not None
)

_NON_RETRYABLE_SQLSTATE_PREFIXES = ("28", "3D", "3F", "42", "0A", "22", "23")

_TRANSIENT_SQLSTATES = frozenset(
    {
        "08001",
        "08003",
        "08004",
        "08006",
        "40001",
        "40P01",
        "57P01",
        "57P02",
        "57P03",
    }
)

_NON_RETRYABLE_DB_MESSAGES = (
    "password authentication failed",
    "authentication failed",
    "no pg_hba.conf entry",
    "does not exist",
    "no such table",
    "no such column",
    "could not translate host name",
    "name or service not known",
    "invalid connection",
    "unsupported",
    "syntax error",
)

_TRANSIENT_DB_MESSAGES = (
    "timeout",
    "timed out",
    "deadlock",
    "lock wait",
    "database is locked",
    "connection reset",
    "server closed the connection",
    "terminating connection",
    "connection unexpectedly",
    "cannot connect now",
    "the database system is starting up",
    "lost connection",
)


class FileSnapshotError(RuntimeError):
    """Base error raised when preparing or verifying an isolated file snapshot."""


class FileModifiedDuringImportError(FileSnapshotError):
    """Raised when source file bytes change while creating a verified snapshot."""


class ChangedFileError(ValueError):
    """Raised when a retry file's SHA-256 differs from the retry manifest."""


def redact_sensitive_text(text: str) -> str:
    """Mask embedded URI credentials and secret key-value tokens in error text."""

    masked = _URI_CREDENTIAL_RE.sub(r"\1***\3", text)
    masked = _KV_SECRET_RE.sub(r"\1=***", masked)
    return " ".join(masked.split())


def _extract_sqlstate(exc: BaseException) -> str | None:
    orig = getattr(exc, "orig", None)
    if orig is None:
        return None
    for attr in ("sqlstate", "pgcode"):
        val = getattr(orig, attr, None)
        if isinstance(val, str) and val:
            return val.upper()
    return None


def _classify_db_operational_error(
    exc: OperationalError | InterfaceError,
    message: str,
) -> tuple[ErrorCategory, bool, str | None]:
    sqlstate = _extract_sqlstate(exc)
    lowered = message.lower()

    if sqlstate and sqlstate.startswith(_NON_RETRYABLE_SQLSTATE_PREFIXES):
        return ErrorCategory.CONFIGURATION, False, sqlstate
    if any(token in lowered for token in _NON_RETRYABLE_DB_MESSAGES):
        return ErrorCategory.CONFIGURATION, False, sqlstate

    if sqlstate and (
        sqlstate in _TRANSIENT_SQLSTATES or sqlstate.startswith("53")
    ):
        return ErrorCategory.TRANSIENT, True, sqlstate
    if any(token in lowered for token in _TRANSIENT_DB_MESSAGES):
        return ErrorCategory.TRANSIENT, True, sqlstate

    return ErrorCategory.DATABASE, False, sqlstate


def classify_exception(exc: BaseException) -> ImportErrorDetail:
    """
    Classify an ETL exception conservatively for reporting and retry policy.

    Checks ``ETLValidationError`` and parse errors strictly before generic
    ``ValueError``, never marks auth/config/schema/validation/integrity errors
    as retryable, and leaves unknown exceptions non-retryable.
    """

    message = redact_sensitive_text(str(exc))
    exc_type = type(exc).__name__

    if isinstance(exc, (FileSnapshotError, ChangedFileError)):
        return ImportErrorDetail(
            type=exc_type,
            category=ErrorCategory.IO,
            retryable=False,
            message=message,
        )

    if isinstance(exc, ETLValidationError):
        return ImportErrorDetail(
            type=exc_type,
            category=ErrorCategory.VALIDATION,
            retryable=False,
            code=exc.code,
            field=exc.field,
            message=message,
        )

    if isinstance(exc, (json.JSONDecodeError, yaml.YAMLError, UnicodeDecodeError)):
        return ImportErrorDetail(
            type=exc_type,
            category=ErrorCategory.MALFORMED,
            retryable=False,
            message=message,
        )

    if isinstance(exc, (ValueError, KeyError, TypeError, LookupError)):
        return ImportErrorDetail(
            type=exc_type,
            category=ErrorCategory.MALFORMED,
            retryable=False,
            message=message,
        )

    if isinstance(exc, IntegrityError):
        return ImportErrorDetail(
            type=exc_type,
            category=ErrorCategory.INTEGRITY,
            retryable=False,
            code=_extract_sqlstate(exc),
            message=message,
        )

    if isinstance(exc, DataError):
        return ImportErrorDetail(
            type=exc_type,
            category=ErrorCategory.VALIDATION,
            retryable=False,
            code=_extract_sqlstate(exc),
            message=message,
        )

    if isinstance(
        exc,
        (
            ProgrammingError,
            NoSuchTableError,
            ArgumentError,
            InvalidRequestError,
        ),
    ):
        return ImportErrorDetail(
            type=exc_type,
            category=ErrorCategory.CONFIGURATION,
            retryable=False,
            code=_extract_sqlstate(exc),
            message=message,
        )

    if isinstance(exc, DisconnectionError):
        return ImportErrorDetail(
            type=exc_type,
            category=ErrorCategory.TRANSIENT,
            retryable=True,
            code=_extract_sqlstate(exc),
            message=message,
        )

    if isinstance(exc, (OperationalError, InterfaceError)):
        category, retryable, sqlstate = _classify_db_operational_error(
            exc, message
        )
        return ImportErrorDetail(
            type=exc_type,
            category=category,
            retryable=retryable,
            code=sqlstate,
            message=message,
        )

    if isinstance(
        exc,
        (
            TimeoutError,
            ConnectionResetError,
            ConnectionAbortedError,
            BrokenPipeError,
        ),
    ):
        return ImportErrorDetail(
            type=exc_type,
            category=ErrorCategory.TRANSIENT,
            retryable=True,
            message=message,
        )

    if isinstance(
        exc,
        (
            PermissionError,
            FileNotFoundError,
            NotADirectoryError,
            IsADirectoryError,
        ),
    ):
        return ImportErrorDetail(
            type=exc_type,
            category=ErrorCategory.IO,
            retryable=False,
            message=message,
        )

    if isinstance(exc, OSError):
        if exc.errno in _TRANSIENT_ERRNOS:
            return ImportErrorDetail(
                type=exc_type,
                category=ErrorCategory.TRANSIENT,
                retryable=True,
                code=str(exc.errno) if exc.errno is not None else None,
                message=message,
            )
        return ImportErrorDetail(
            type=exc_type,
            category=ErrorCategory.IO,
            retryable=False,
            code=str(exc.errno) if exc.errno is not None else None,
            message=message,
        )

    return ImportErrorDetail(
        type=exc_type,
        category=ErrorCategory.UNKNOWN,
        retryable=False,
        message=message,
    )
