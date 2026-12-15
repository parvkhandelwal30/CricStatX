"""Request ID correlation, timing, and baseline security header middleware."""

from __future__ import annotations

from collections.abc import Sequence
import logging
import re
import time
import uuid

from fastapi import Request, status
from starlette.middleware.base import BaseHTTPMiddleware, RequestResponseEndpoint
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.responses import Response
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.api.errors import build_error_json_response
from app.core.logging import API_LOGGER_NAME, reset_request_id, set_request_id
from app.core.rate_limit import AppRateLimiter, RateLimitBackendUnavailableError

VALID_REQUEST_ID_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
DEFAULT_PERMISSIONS_POLICY = (
    "accelerometer=(), camera=(), geolocation=(), gyroscope=(), "
    "magnetometer=(), microphone=(), payment=(), usb=()"
)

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


def _normalize_host_header(raw_value: bytes) -> bytes:
    """
    Lowercase incoming Host headers for DNS case-insensitivity and reject
    malformed multi-colon or invalid-port representations before matching.
    """

    lowered = raw_value.lower()
    if b":" not in lowered:
        return lowered
    host_part, sep, port_part = lowered.partition(b":")
    if b":" in port_part or not port_part.isdigit():
        return b""
    port = int(port_part)
    if not (1 <= port <= 65535):
        return b""
    return host_part + sep + port_part


class CaseInsensitiveTrustedHostMiddleware(TrustedHostMiddleware):
    """
    Starlette ``TrustedHostMiddleware`` configured with ``www_redirect=False``
    and DNS case-insensitive ``Host`` matching.
    """

    def __init__(self, app: ASGIApp, allowed_hosts: Sequence[str]) -> None:
        super().__init__(app, allowed_hosts=list(allowed_hosts), www_redirect=False)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] in ("http", "websocket"):
            headers = [
                (
                    name,
                    _normalize_host_header(value) if name == b"host" else value,
                )
                for name, value in scope.get("headers", ())
            ]
            normalized_scope: Scope = {**scope, "headers": headers}
            await super().__call__(normalized_scope, receive, send)
            return
        await super().__call__(scope, receive, send)


class RateLimitMiddleware:
    """
    ASGI rate-limiting middleware placed inside ``CORSMiddleware`` and before
    route/database execution so blocked requests never acquire DB sessions
    while preserving CORS, correlation ID, and baseline security headers.
    """

    def __init__(self, app: ASGIApp, *, rate_limiter: AppRateLimiter) -> None:
        self.app = app
        self.rate_limiter = rate_limiter

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        method = str(scope.get("method", "GET"))
        path = str(scope.get("path", "/"))
        client_addr = scope.get("client")
        client_host = client_addr[0] if client_addr else None

        try:
            classification, decision = await self.rate_limiter.evaluate(
                method=method,
                path=path,
                client_host=client_host,
            )
        except RateLimitBackendUnavailableError:
            await self._send_unavailable_503(
                scope,
                receive,
                send,
                log_message="Rate-limiting subsystem unavailable; failing closed with HTTP 503",
            )
            return
        except Exception as exc:
            await self._send_unavailable_503(
                scope,
                receive,
                send,
                log_message=(
                    "Unexpected rate-limiting failure "
                    f"({type(exc).__name__}); failing closed with HTTP 503"
                ),
            )
            return

        if decision is None:
            await self.app(scope, receive, send)
            return

        rate_limit_headers = {
            "X-RateLimit-Limit": str(decision.limit),
            "X-RateLimit-Remaining": str(decision.remaining),
            "X-RateLimit-Reset": str(decision.reset_epoch_seconds),
        }

        if not decision.allowed:
            request = Request(scope, receive=receive)
            _logger.warning(
                "Client request throttled by rate limiter",
                extra={
                    "event": "rate_limit_exceeded",
                    "error_code": "RATE_LIMIT_EXCEEDED",
                    "status_code": status.HTTP_429_TOO_MANY_REQUESTS,
                    "rate_limit_tier": classification.tier.value,
                },
            )
            response = build_error_json_response(
                request,
                code="RATE_LIMIT_EXCEEDED",
                message=(
                    f"Rate limit exceeded. Retry after "
                    f"{decision.retry_after_seconds} seconds."
                ),
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            )
            response.headers["Retry-After"] = str(decision.retry_after_seconds)
            for header_name, header_value in rate_limit_headers.items():
                response.headers[header_name] = header_value
            await response(scope, receive, send)
            return

        encoded_headers = [
            (k.lower().encode("latin-1"), v.encode("latin-1"))
            for k, v in rate_limit_headers.items()
        ]

        async def _send_with_rate_limit_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                existing = list(message.get("headers", ()))
                existing.extend(encoded_headers)
                message = {**message, "headers": existing}
            await send(message)

        await self.app(scope, receive, _send_with_rate_limit_headers)

    @staticmethod
    async def _send_unavailable_503(
        scope: Scope,
        receive: Receive,
        send: Send,
        *,
        log_message: str,
    ) -> None:
        request = Request(scope, receive=receive)
        _logger.error(
            log_message,
            extra={
                "event": "rate_limit_unavailable",
                "error_code": "SERVICE_UNAVAILABLE",
                "status_code": status.HTTP_503_SERVICE_UNAVAILABLE,
            },
        )
        response = build_error_json_response(
            request,
            code="SERVICE_UNAVAILABLE",
            message="Rate limiting service is temporarily unavailable.",
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        )
        await response(scope, receive, send)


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

    def __init__(
        self,
        app: ASGIApp,
        *,
        enable_hsts: bool = False,
        hsts_max_age_seconds: int = 31_536_000,
    ) -> None:
        super().__init__(app)
        self.enable_hsts = enable_hsts
        self.hsts_max_age_seconds = hsts_max_age_seconds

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
            response.headers.setdefault("X-Frame-Options", "DENY")
            response.headers.setdefault("Referrer-Policy", "no-referrer")
            response.headers.setdefault(
                "Permissions-Policy", DEFAULT_PERMISSIONS_POLICY
            )
            if (
                self.enable_hsts
                and self.hsts_max_age_seconds > 0
                and request.url.scheme.lower() == "https"
            ):
                response.headers.setdefault(
                    "Strict-Transport-Security",
                    f"max-age={self.hsts_max_age_seconds}",
                )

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
