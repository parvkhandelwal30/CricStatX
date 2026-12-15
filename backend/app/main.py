"""FastAPI application factory and entrypoint for CricStatX."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy.orm import Session, sessionmaker

from app.api.errors import register_exception_handlers
from app.api.middleware import (
    InnerErrorSafetyMiddleware,
    RequestContextAndSecurityMiddleware,
)
from app.api.v1.routers.analytics import router as analytics_router
from app.api.v1.routers.health import router as health_router
from app.api.v1.routers.innings import router as innings_router
from app.api.v1.routers.matches import router as matches_router
from app.core.logging import configure_logging
from app.core.settings import Settings, get_settings


def create_app(
    app_settings: Settings | None = None,
    *,
    session_factory: sessionmaker[Session] | None = None,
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
    if session_factory is not None:
        application.state.session_factory = session_factory

    register_exception_handlers(application)

    # Starlette executes add_middleware in reverse (last added is outermost):
    # 1. InnerErrorSafetyMiddleware sits inside CORSMiddleware so unhandled
    #    exceptions convert to sanitized ErrorResponse 500 JSON before CORS runs.
    # 2. CORSMiddleware wraps ExceptionMiddleware and InnerErrorSafetyMiddleware
    #    so handled and unhandled 4xx/5xx responses retain applicable CORS headers.
    # 3. RequestContextAndSecurityMiddleware sits outermost so every response
    #    (including CORS preflights and errors) receives X-Request-ID and security headers.
    application.add_middleware(InnerErrorSafetyMiddleware)
    application.add_middleware(
        CORSMiddleware,
        allow_origins=list(resolved_settings.cors_origins),
        allow_credentials=resolved_settings.cors_allow_credentials,
        allow_methods=list(resolved_settings.cors_allow_methods),
        allow_headers=list(resolved_settings.cors_allow_headers),
        expose_headers=list(resolved_settings.cors_expose_headers),
    )
    application.add_middleware(RequestContextAndSecurityMiddleware)

    application.include_router(health_router, prefix=resolved_settings.api_v1_prefix)
    application.include_router(matches_router, prefix=resolved_settings.api_v1_prefix)
    application.include_router(innings_router, prefix=resolved_settings.api_v1_prefix)
    application.include_router(analytics_router, prefix=resolved_settings.api_v1_prefix)
    return application


app = create_app()
