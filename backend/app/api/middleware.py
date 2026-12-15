"""Request ID correlation, timing, and baseline security header middleware."""

from __future__ import annotations

import logging
import re
import time
import uuid

from fastapi import Request, status
from starlette.middleware.base import BaseHTTPMiddleware, RequestResponseEndpoint
from starlette.responses import Response
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.api.errors import build_error_json_response
from app.core.logging import API_LOGGER_NAME, reset_request_id, set_request_id

VALID_REQUEST_ID_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")

_logger = logging.getLogger(API_LOGGER_NAME)


def resolve_request_id(header_value: str | None) -> str:
    """
    Validate an incoming ``X-Request-ID`` or generate a clean UUID4 hex token.

    Rejects empty, oversized (>64 chars), control-character, or punctuation-heavy
    values so client-supplied headers cannot pollute structured logs.
    """

    if header_value is not None:
        candidate = header_value.strip()
        if VALID_REQUEST_ID_PATTERN.fullmatch(candidate):
            return candidate
    return uuid.uuid4().hex


def _safe_route_label(request: Request) -> str:
    """Return the request path without query string or sensitive parameters."""

    return request.url.path


class InnerErrorSafetyMiddleware:
    """
    ASGI safety-net placed inside ``CORSMiddleware`` so unhandled exceptions
    escaping routes/dependencies are converted to sanitized ``ErrorResponse``
    ``500`` JSON BEFORE unwinding ``CORSMiddleware``, preserving CORS headers
    on internal server errors alongside outer request-ID and security headers.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        response_started = False

        async def _tracking_send(message: Message) -> None:
            nonlocal response_started
            if message["type"] == "http.response.start":
                response_started = True
            await send(message)

        try:
            await self.app(scope, receive, _tracking_send)
        except Exception as exc:
            if response_started:
                raise
            request = Request(scope, receive=receive)
            _logger.exception(
                "Unhandled internal server error",
                exc_info=exc,
                extra={
                    "event": "internal_error",
                    "error_code": "INTERNAL_SERVER_ERROR",
                    "status_code": status.HTTP_500_INTERNAL_SERVER_ERROR,
                },
            )
            response = build_error_json_response(
                request,
                code="INTERNAL_SERVER_ERROR",
                message="An unexpected internal error occurred.",
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )
            await response(scope, receive, send)


class RequestContextAndSecurityMiddleware(BaseHTTPMiddleware):
    """
    Assigns validated correlation IDs, measures request duration without touching
    query strings or request bodies, emits structured access logs, and sets
    baseline security response headers.
    """

    async def dispatch(
        self,
        request: Request,
        call_next: RequestResponseEndpoint,
    ) -> Response:
        request_id = resolve_request_id(request.headers.get("X-Request-ID"))
        request.state.request_id = request_id
        token = set_request_id(request_id)
        started_at = time.perf_counter()

        try:
            try:
                response = await call_next(request)
            except Exception as exc:
                _logger.exception(
                    "Unhandled middleware-boundary exception",
                    exc_info=exc,
                    extra={
                        "event": "internal_error",
                        "error_code": "INTERNAL_SERVER_ERROR",
                        "status_code": status.HTTP_500_INTERNAL_SERVER_ERROR,
                        "request_id": request_id,
                    },
                )
                response = build_error_json_response(
                    request,
                    code="INTERNAL_SERVER_ERROR",
                    message="An unexpected internal error occurred.",
                    status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                )

            duration_ms = round((time.perf_counter() - started_at) * 1000.0, 2)
            response.headers["X-Request-ID"] = request_id
            response.headers["X-Process-Time-Ms"] = f"{duration_ms:.2f}"
            response.headers.setdefault("X-Content-Type-Options", "nosniff")

            _logger.info(
                "HTTP request completed",
                extra={
                    "event": "http_request",
                    "method": request.method,
                    "path": _safe_route_label(request),
                    "status_code": response.status_code,
                    "duration_ms": duration_ms,
                    "request_id": request_id,
                },
            )
            return response
        finally:
            reset_request_id(token)
