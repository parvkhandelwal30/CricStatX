"""Centralized infrastructure exception hierarchy and FastAPI error handlers."""

from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence
from typing import Any

from fastapi import FastAPI, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import ValidationError
from sqlalchemy.exc import (
    DBAPIError,
    InterfaceError,
    OperationalError,
    SQLAlchemyError,
    TimeoutError as SQLTimeoutError,
)
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.core.database import ReadOnlyDatabaseViolationError
from app.core.logging import API_LOGGER_NAME, request_id_ctx, sanitize_log_text
from app.schemas.analytics.v1.common import ErrorDetail, ErrorResponse

_logger = logging.getLogger(API_LOGGER_NAME)


class ApiError(Exception):
    """Base infrastructure exception mapped cleanly to ``ErrorResponse`` JSON."""

    def __init__(
        self,
        message: str,
        *,
        code: str = "API_ERROR",
        status_code: int = status.HTTP_400_BAD_REQUEST,
        details: tuple[ErrorDetail, ...] = (),
    ) -> None:
        super().__init__(message)
        self.message = message
        self.code = code
        self.status_code = status_code
        self.details = details


class ResourceNotFoundError(ApiError):
    """Raised when an explicitly requested API resource does not exist."""

    def __init__(
        self,
        message: str = "Requested resource was not found.",
        *,
        code: str = "RESOURCE_NOT_FOUND",
        details: tuple[ErrorDetail, ...] = (),
    ) -> None:
        super().__init__(
            message,
            code=code,
            status_code=status.HTTP_404_NOT_FOUND,
            details=details,
        )


class InvalidAnalyticsScopeError(ApiError):
    """Raised when analytics scope parameters fail domain or API invariants."""

    def __init__(
        self,
        message: str = "Invalid analytics scope parameters.",
        *,
        code: str = "INVALID_ANALYTICS_SCOPE",
        details: tuple[ErrorDetail, ...] = (),
    ) -> None:
        super().__init__(
            message,
            code=code,
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            details=details,
        )


class ServiceUnavailableError(ApiError):
    """Raised when a required backend dependency (such as PostgreSQL) is unavailable."""

    def __init__(
        self,
        message: str = "Required backend service is currently unavailable.",
        *,
        code: str = "SERVICE_UNAVAILABLE",
        details: tuple[ErrorDetail, ...] = (),
    ) -> None:
        super().__init__(
            message,
            code=code,
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            details=details,
        )


class RateLimitExceededError(ApiError):
    """Raised when a client exceeds the configured API rate-limit quota."""

    def __init__(
        self,
        message: str = "Rate limit exceeded.",
        *,
        code: str = "RATE_LIMIT_EXCEEDED",
        details: tuple[ErrorDetail, ...] = (),
    ) -> None:
        super().__init__(
            message,
            code=code,
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            details=details,
        )


def current_request_id(request: Request) -> str | None:
    """Resolve the active request ID from request state or contextvars."""

    state_id = getattr(request.state, "request_id", None)
    if isinstance(state_id, str) and state_id:
        return state_id
    return request_id_ctx.get()


def build_error_json_response(
    request: Request,
    *,
    code: str,
    message: str,
    status_code: int,
    details: tuple[ErrorDetail, ...] = (),
) -> JSONResponse:
    """Construct a JSONResponse serialized strictly via P1.2 ``ErrorResponse``."""

    request_id = current_request_id(request)
    envelope = ErrorResponse(
        code=code,
        message=message,
        status=status_code,
        request_id=request_id,
        details=details,
    )
    headers = {"X-Request-ID": request_id} if request_id else None
    return JSONResponse(
        status_code=status_code,
        content=envelope.model_dump(mode="json"),
        headers=headers,
    )


def _format_validation_details(
    errors: Sequence[Mapping[str, Any]],
) -> tuple[ErrorDetail, ...]:
    details: list[ErrorDetail] = []
    for item in errors:
        raw_loc = item.get("loc", ())
        parts = [str(part) for part in raw_loc]
        if len(parts) > 1 and parts[0] in {"query", "body", "path", "header"}:
            parts = parts[1:]
        field = ".".join(parts) if parts else None
        reason = sanitize_log_text(str(item.get("msg", "Invalid request input.")))
        err_code = str(item.get("type", "validation_error"))
        details.append(ErrorDetail(field=field, reason=reason, code=err_code))
    return tuple(details)


def _is_database_unavailable_error(exc: SQLAlchemyError) -> bool:
    if isinstance(exc, (OperationalError, SQLTimeoutError, InterfaceError)):
        return True
    if isinstance(exc, DBAPIError) and exc.connection_invalidated:
        return True
    return False


def register_exception_handlers(app: FastAPI) -> None:
    """Register centralized exception handlers returning P1.2 ``ErrorResponse`` envelopes."""

    @app.exception_handler(ApiError)
    async def _handle_api_error(request: Request, exc: ApiError) -> JSONResponse:
        log_fn = _logger.error if exc.status_code >= 500 else _logger.warning
        log_fn(
            sanitize_log_text(exc.message),
            extra={
                "event": "api_error",
                "error_code": exc.code,
                "status_code": exc.status_code,
            },
        )
        return build_error_json_response(
            request,
            code=exc.code,
            message=exc.message,
            status_code=exc.status_code,
            details=exc.details,
        )

    @app.exception_handler(RequestValidationError)
    async def _handle_request_validation_error(
        request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        details = _format_validation_details(exc.errors())
        _logger.warning(
            "Request validation failed",
            extra={
                "event": "validation_error",
                "error_code": "VALIDATION_ERROR",
                "status_code": status.HTTP_422_UNPROCESSABLE_CONTENT,
            },
        )
        return build_error_json_response(
            request,
            code="VALIDATION_ERROR",
            message="Request validation failed.",
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            details=details,
        )

    @app.exception_handler(ValidationError)
    async def _handle_pydantic_validation_error(
        request: Request, exc: ValidationError
    ) -> JSONResponse:
        details = _format_validation_details(exc.errors())
        _logger.warning(
            "Schema validation failed",
            extra={
                "event": "validation_error",
                "error_code": "VALIDATION_ERROR",
                "status_code": status.HTTP_422_UNPROCESSABLE_CONTENT,
            },
        )
        return build_error_json_response(
            request,
            code="VALIDATION_ERROR",
            message="Request validation failed.",
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            details=details,
        )

    @app.exception_handler(StarletteHTTPException)
    async def _handle_http_exception(
        request: Request, exc: StarletteHTTPException
    ) -> JSONResponse:
        http_status = exc.status_code
        if http_status == status.HTTP_404_NOT_FOUND:
            code = "RESOURCE_NOT_FOUND"
            message = "Requested resource was not found."
        elif http_status == status.HTTP_405_METHOD_NOT_ALLOWED:
            code = "METHOD_NOT_ALLOWED"
            message = "HTTP method is not allowed for this endpoint."
        elif http_status >= 500:
            code = "INTERNAL_SERVER_ERROR"
            message = "An unexpected internal error occurred."
        else:
            code = "HTTP_ERROR"
            message = (
                sanitize_log_text(str(exc.detail))
                if isinstance(exc.detail, str) and exc.detail
                else "Request could not be completed."
            )

        _logger.warning(
            "HTTP exception handled",
            extra={
                "event": "http_exception",
                "error_code": code,
                "status_code": http_status,
            },
        )
        return build_error_json_response(
            request,
            code=code,
            message=message,
            status_code=http_status,
        )

    @app.exception_handler(SQLAlchemyError)
    async def _handle_sqlalchemy_error(
        request: Request, exc: SQLAlchemyError
    ) -> JSONResponse:
        if _is_database_unavailable_error(exc):
            _logger.error(
                "Database unavailable while handling request",
                exc_info=exc,
                extra={
                    "event": "database_unavailable",
                    "error_code": "DATABASE_UNAVAILABLE",
                    "status_code": status.HTTP_503_SERVICE_UNAVAILABLE,
                },
            )
            return build_error_json_response(
                request,
                code="DATABASE_UNAVAILABLE",
                message="Database service is currently unavailable.",
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            )

        _logger.exception(
            "Unexpected database error while handling request",
            exc_info=exc,
            extra={
                "event": "database_error",
                "error_code": "DATABASE_ERROR",
                "status_code": status.HTTP_500_INTERNAL_SERVER_ERROR,
            },
        )
        return build_error_json_response(
            request,
            code="DATABASE_ERROR",
            message="A database error occurred while processing the request.",
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        )

    @app.exception_handler(ReadOnlyDatabaseViolationError)
    async def _handle_readonly_violation(
        request: Request, exc: ReadOnlyDatabaseViolationError
    ) -> JSONResponse:
        _logger.exception(
            "Read-only API database boundary violation",
            exc_info=exc,
            extra={
                "event": "readonly_violation",
                "error_code": "INTERNAL_SERVER_ERROR",
                "status_code": status.HTTP_500_INTERNAL_SERVER_ERROR,
            },
        )
        return build_error_json_response(
            request,
            code="INTERNAL_SERVER_ERROR",
            message="An unexpected internal error occurred.",
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        )

    @app.exception_handler(Exception)
    async def _handle_unexpected_error(
        request: Request, exc: Exception
    ) -> JSONResponse:
        _logger.exception(
            "Unhandled internal server error",
            exc_info=exc,
            extra={
                "event": "internal_error",
                "error_code": "INTERNAL_SERVER_ERROR",
                "status_code": status.HTTP_500_INTERNAL_SERVER_ERROR,
            },
        )
        return build_error_json_response(
            request,
            code="INTERNAL_SERVER_ERROR",
            message="An unexpected internal error occurred.",
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        )
