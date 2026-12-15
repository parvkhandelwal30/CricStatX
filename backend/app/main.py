"""FastAPI application factory and entrypoint for CricStatX."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy.orm import Session, sessionmaker
from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware

from app.api.errors import register_exception_handlers
from app.api.middleware import (
    CaseInsensitiveTrustedHostMiddleware,
    InnerErrorSafetyMiddleware,
    RateLimitMiddleware,
    RequestContextAndSecurityMiddleware,
)
from app.api.v1.routers.analytics import router as analytics_router
from app.api.v1.routers.health import router as health_router
from app.api.v1.routers.innings import router as innings_router
from app.api.v1.routers.matches import router as matches_router
from app.core.logging import configure_logging
from app.core.rate_limit import RateLimiterBackend, build_rate_limiter_from_settings
from app.core.settings import Settings, get_settings


def create_app(
    app_settings: Settings | None = None,
    *,
    session_factory: sessionmaker[Session] | None = None,
    rate_limit_backend: RateLimiterBackend | None = None,
) -> FastAPI:
    """
    Create and configure an isolated CricStatX FastAPI application instance.

    Deliberately avoids import-time or startup database connections so application
    initialization stays fast, deterministic, and testable without live PostgreSQL.
    """

    resolved_settings = app_settings if app_settings is not None else get_settings()
    logger = configure_logging(
        resolved_settings.log_level,
        json_logs=resolved_settings.log_json,
        db_echo=resolved_settings.db_echo,
    )

    rate_limiter = build_rate_limiter_from_settings(
        resolved_settings,
        primary_backend=rate_limit_backend,
    )

    @asynccontextmanager
    async def _lifespan(application: FastAPI) -> AsyncIterator[None]:
        logger.info(
            "Starting CricStatX API application",
            extra={
                "event": "app_startup",
            },
        )
        try:
            yield
        finally:
            active_limiter = getattr(application.state, "rate_limiter", None)
            if active_limiter is not None:
                await active_limiter.close()
            owned_engine = getattr(application.state, "owned_engine", None)
            if owned_engine is not None:
                owned_engine.dispose()
                application.state.owned_engine = None
            logger.info(
                "Shutting down CricStatX API application",
                extra={
                    "event": "app_shutdown",
                },
            )

    application = FastAPI(
        title=resolved_settings.app_name,
        description=resolved_settings.app_description,
        version=resolved_settings.app_version,
        lifespan=_lifespan,
    )

    application.state.settings = resolved_settings
    application.state.owned_engine = None
    application.state.rate_limiter = rate_limiter
    if session_factory is not None:
        application.state.session_factory = session_factory

    register_exception_handlers(application)

    # Starlette executes add_middleware in reverse (last added is outermost):
    # 1. InnerErrorSafetyMiddleware sits inside RateLimitMiddleware and CORSMiddleware
    #    so unhandled exceptions convert to sanitized ErrorResponse 500 JSON first.
    # 2. RateLimitMiddleware (when enabled) enforces route quotas inside CORSMiddleware
    #    and before DB dependencies run, preserving CORS/security headers on 429/503.
    # 3. CORSMiddleware wraps ExceptionMiddleware, InnerErrorSafetyMiddleware, and
    #    RateLimitMiddleware so handled, throttled, and error responses retain CORS headers.
    # 4. CaseInsensitiveTrustedHostMiddleware validates Host before CORS or rate limiting.
    # 5. RequestContextAndSecurityMiddleware sits outside TrustedHostMiddleware so
    #    every response (including 400 host rejections, 429s, CORS preflights, and errors)
    #    receives X-Request-ID, timing, and security response headers.
    # 6. ProxyHeadersMiddleware (outermost, only when explicitly enabled with
    #    validated trusted_proxies) normalizes client/scheme before HSTS & rate limits.
    application.add_middleware(InnerErrorSafetyMiddleware)
    if rate_limiter is not None:
        application.add_middleware(
            RateLimitMiddleware,
            rate_limiter=rate_limiter,
        )
    application.add_middleware(
        CORSMiddleware,
        allow_origins=list(resolved_settings.cors_origins),
        allow_credentials=resolved_settings.cors_allow_credentials,
        allow_methods=list(resolved_settings.cors_allow_methods),
        allow_headers=list(resolved_settings.cors_allow_headers),
        expose_headers=list(resolved_settings.cors_expose_headers),
    )
    application.add_middleware(
        CaseInsensitiveTrustedHostMiddleware,
        allowed_hosts=list(resolved_settings.allowed_hosts),
    )
    application.add_middleware(
        RequestContextAndSecurityMiddleware,
        enable_hsts=resolved_settings.enable_hsts,
        hsts_max_age_seconds=resolved_settings.hsts_max_age_seconds,
    )
    if resolved_settings.enable_proxy_headers and resolved_settings.trusted_proxies:
        application.add_middleware(
            ProxyHeadersMiddleware,  # type: ignore[arg-type]
            trusted_hosts=list(resolved_settings.trusted_proxies),
        )

    application.include_router(health_router, prefix=resolved_settings.api_v1_prefix)
    application.include_router(matches_router, prefix=resolved_settings.api_v1_prefix)
    application.include_router(innings_router, prefix=resolved_settings.api_v1_prefix)
    application.include_router(analytics_router, prefix=resolved_settings.api_v1_prefix)
    return application


app = create_app()
